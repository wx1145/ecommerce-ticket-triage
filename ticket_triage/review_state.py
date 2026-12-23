"""人工审核状态、持久化与导出。"""

from __future__ import annotations

import copy
import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from .constants import (
    ACTIONS,
    CATEGORIES,
    DECISION_REJECT,
    DECISIONS,
    EDITABLE_FIELDS,
    PRIORITIES,
    STATUS_APPROVED,
    STATUS_EDITED,
    STATUS_PENDING,
    STATUS_REJECTED,
)
from .excel_io import write_review_workbook
from .pipeline import load_queue, save_queue
from .validation import ReviewFieldError, validate_human_fields


class ReviewError(ValueError):
    """审核操作不合法或当前状态不允许该操作。"""


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _original_fields(item: dict[str, Any]) -> dict[str, Any]:
    analysis = item.get("analysis") or {}
    return {
        "category": analysis.get("category", "其他"),
        "priority": analysis.get("priority", "中"),
        "order_id": analysis.get("order_id", ""),
        "product": analysis.get("product", ""),
        "issue_summary": analysis.get("issue_summary", ""),
        "requested_action": analysis.get("requested_action", "无法判断"),
        "reply_draft": item.get("reply_draft", ""),
    }


def _current_fields(item: dict[str, Any]) -> dict[str, Any]:
    base = _original_fields(item)
    final = (item.get("review") or {}).get("final")
    if isinstance(final, dict):
        for key in EDITABLE_FIELDS:
            if key in final:
                base[key] = final[key]
    return base


class ReviewStore:
    """一个批次的审核状态。所有修改在进程内加锁并持久化到队列 JSON。"""

    def __init__(
        self,
        queue: dict[str, Any],
        queue_path: Path | str | None = None,
        output_path: Path | str | None = None,
        events_path: Path | str | None = None,
    ) -> None:
        self.queue = queue
        self.queue_path = Path(queue_path) if queue_path else None
        self.output_path = Path(output_path) if output_path else None
        self.events_path = Path(events_path) if events_path else None
        if self.queue_path and not self.events_path:
            self.events_path = self.queue_path.with_name(self.queue_path.stem + ".events.jsonl")
        self._lock = threading.RLock()

    @classmethod
    def from_file(
        cls,
        queue_path: Path | str,
        output_path: Path | str | None = None,
    ) -> "ReviewStore":
        queue_path = Path(queue_path)
        return cls(load_queue(queue_path), queue_path=queue_path, output_path=output_path)

    def progress(self) -> dict[str, int]:
        with self._lock:
            return self._progress_locked()

    def _progress_locked(self) -> dict[str, int]:
        counts = {
            "total": len(self.queue.get("items", [])),
            "pending": 0,
            "confirmed": 0,
            "modified": 0,
            "rejected": 0,
        }
        for item in self.queue.get("items", []):
            status = (item.get("review") or {}).get("status", STATUS_PENDING)
            if status == STATUS_PENDING:
                counts["pending"] += 1
            elif status == STATUS_APPROVED:
                counts["confirmed"] += 1
            elif status == STATUS_EDITED:
                counts["modified"] += 1
            elif status == STATUS_REJECTED:
                counts["rejected"] += 1
        counts["approved_total"] = counts["confirmed"] + counts["modified"]
        return counts

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "meta": copy.deepcopy(self.queue.get("meta") or {}),
                "items": copy.deepcopy(self.queue.get("items") or []),
                "progress": self._progress_locked(),
                "schema": {
                    "categories": list(CATEGORIES),
                    "priorities": list(PRIORITIES),
                    "actions": list(ACTIONS),
                },
            }

    def _find_item_locked(self, ticket_id: str) -> dict[str, Any]:
        for item in self.queue.get("items", []):
            if str((item.get("ticket") or {}).get("ticket_id", "")) == str(ticket_id):
                return item
        raise ReviewError(f"找不到工单：{ticket_id}")

    def record_review(
        self,
        ticket_id: str,
        decision: str,
        reviewer: str,
        fields: dict[str, Any] | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        if decision not in DECISIONS:
            raise ReviewError(f"无效审核决定：{decision!r}")
        if not isinstance(reviewer, str) or not reviewer.strip():
            raise ReviewError("审核人不能为空")
        reviewer = reviewer.strip()[:80]
        if fields is None:
            fields = {}
        if not isinstance(fields, dict):
            raise ReviewError("字段数据格式不正确")

        with self._lock:
            item = self._find_item_locked(ticket_id)
            original = _original_fields(item)
            base = _current_fields(item)
            try:
                final = validate_human_fields(fields, base)
            except ReviewFieldError as exc:
                raise ReviewError(str(exc)) from exc

            changed = [
                key
                for key in EDITABLE_FIELDS
                if str(final.get(key, "")) != str(original.get(key, ""))
            ]
            if decision == DECISION_REJECT:
                status = STATUS_REJECTED
            elif changed:
                status = STATUS_EDITED
            else:
                status = STATUS_APPROVED

            reviewed_at = _now_iso()
            review = item.setdefault("review", {})
            review["status"] = status
            review["reviewer"] = reviewer
            review["reviewed_at"] = reviewed_at
            review["note"] = str(note or "").strip()[:500]
            review["final"] = final

            self._persist_locked()
            self._append_event_locked(
                {
                    "reviewed_at": reviewed_at,
                    "ticket_id": ticket_id,
                    "decision": decision,
                    "status": status,
                    "reviewer": reviewer,
                    "changed_fields": changed,
                    "note": review["note"],
                }
            )
            return copy.deepcopy(item)

    def _persist_locked(self) -> None:
        if self.queue_path is not None:
            save_queue(self.queue_path, self.queue)

    def _append_event_locked(self, event: dict[str, Any]) -> None:
        if self.events_path is None:
            return
        try:
            self.events_path.parent.mkdir(parents=True, exist_ok=True)
            with self.events_path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError:
            # 审计事件写失败不应该丢失已保存的审核状态；调用方仍能在界面看到状态。
            pass

    def export(self) -> dict[str, Any]:
        if self.output_path is None:
            raise ReviewError("未指定导出路径")
        with self._lock:
            progress = self._progress_locked()
            if progress["pending"] > 0:
                raise ReviewError(f"还有 {progress['pending']} 条工单待审核，不能导出")
            path = write_review_workbook(self.queue, self.output_path)
            exported_at = _now_iso()
            meta = self.queue.setdefault("meta", {})
            meta["exported_at"] = exported_at
            self._persist_locked()
            return {
                "output_path": str(path.resolve()),
                "exported_at": exported_at,
                "progress": progress,
                "approved_rows": progress["approved_total"],
                "total_rows": progress["total"],
            }

    def all_reviewed(self) -> bool:
        return self.progress()["pending"] == 0

    def read_export(self) -> bytes:
        if self.output_path is None:
            raise ReviewError("尚未导出")
        with self._lock:
            if not self.output_path.is_file():
                raise ReviewError("尚未导出，请先点击“导出 Excel”")
            return self.output_path.read_bytes()
