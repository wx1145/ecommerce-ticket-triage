"""Excel 输入读取与人工确认后的结果导出。"""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .constants import APPROVED_STATUSES
from .models import Ticket


class InputDataError(ValueError):
    """输入 Excel 格式或数据有问题。"""


def _norm_header(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = text.replace("（可选）", "").replace("(可选)", "")
    return re.sub(r"[\s_\-]+", "", text)


_INPUT_ALIASES: dict[str, set[str]] = {
    "message": {
        _norm_header(v)
        for v in (
            "customer_message",
            "message",
            "客户消息",
            "评价内容",
            "售后消息",
            "消息内容",
            "消息",
            "内容",
            "用户评价",
            "用户反馈",
        )
    },
    "ticket_id": {
        _norm_header(v)
        for v in ("ticket_id", "ticketid", "工单编号", "工单号", "工单id", "编号")
    },
    "channel": {_norm_header(v) for v in ("channel", "渠道", "来源", "平台")},
    "provided_order_id": {
        _norm_header(v)
        for v in (
            "provided_order_id",
            "order_id",
            "orderid",
            "订单号",
            "订单编号",
            "提供订单号",
            "订单id",
        )
    },
}


def cell_to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return format(value, ".15g")
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=" ")
    return str(value).strip()


def load_tickets(path: Path | str) -> list[Ticket]:
    """读取第一个包含“客户消息”列的工作表。表头允许出现在前 20 行内；必需列只有“客户消息”。"""
    path = Path(path)
    if not path.is_file():
        raise InputDataError(f"找不到输入文件：{path}")
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - openpyxl 对坏文件抛的异常类型较杂
        raise InputDataError(f"无法读取 Excel 文件：{path}（{exc}）") from exc

    found: tuple[list[tuple[Any, ...]], int, dict[str, int]] | None = None
    try:
        for sheet in workbook.worksheets:
            rows = list(sheet.iter_rows(values_only=True))
            header_index: int | None = None
            column_map: dict[str, int] = {}
            for row_index, row in enumerate(rows[:20]):
                mapping: dict[str, int] = {}
                for col_index, value in enumerate(row):
                    normalized = _norm_header(value)
                    if not normalized:
                        continue
                    for canonical, aliases in _INPUT_ALIASES.items():
                        if normalized in aliases and canonical not in mapping:
                            mapping[canonical] = col_index
                if "message" in mapping:
                    header_index = row_index
                    column_map = mapping
                    break
            if header_index is not None:
                found = (rows, header_index, column_map)
                break
    finally:
        workbook.close()

    if found is None:
        raise InputDataError(
            "找不到包含“客户消息”列的工作表（表头需在前 20 行内）。"
            "请把消息列命名为“客户消息/评价内容/售后消息/消息内容/内容/customer_message”之一。"
        )
    rows, header_index, column_map = found

    def get(row: tuple[Any, ...], key: str) -> str:
        if key not in column_map:
            return ""
        index = column_map[key]
        return cell_to_text(row[index]) if index < len(row) else ""

    tickets: list[Ticket] = []
    seen_ids: dict[str, int] = {}
    for excel_row_number, row in enumerate(rows[header_index + 1:], start=header_index + 2):
        values = [cell_to_text(value) for value in row]
        if not any(values):
            continue
        message = get(row, "message")
        if not message:
            raise InputDataError(f"第 {excel_row_number} 行的“客户消息”为空")
        ticket_id = get(row, "ticket_id") or f"AUTO-{excel_row_number:04d}"
        key = ticket_id.casefold()
        if key in seen_ids:
            raise InputDataError(
                f"工单编号重复：{ticket_id}（第 {seen_ids[key]} 行和第 {excel_row_number} 行）"
            )
        seen_ids[key] = excel_row_number
        tickets.append(
            Ticket(
                ticket_id=ticket_id,
                channel=get(row, "channel") or "未提供",
                message=message,
                provided_order_id=get(row, "provided_order_id"),
            )
        )

    if not tickets:
        raise InputDataError("没有可分析的数据行")
    return tickets


def _effective_fields(item: dict[str, Any]) -> dict[str, Any]:
    analysis = item.get("analysis") or {}
    fields = {
        "category": analysis.get("category", "其他"),
        "priority": analysis.get("priority", "中"),
        "order_id": analysis.get("order_id", ""),
        "product": analysis.get("product", ""),
        "issue_summary": analysis.get("issue_summary", ""),
        "requested_action": analysis.get("requested_action", "无法判断"),
        "reply_draft": item.get("reply_draft", ""),
    }
    review = item.get("review") or {}
    final = review.get("final")
    if isinstance(final, dict):
        for key in fields:
            if key in final:
                fields[key] = final[key]
    return fields


def _format_flags(flags: Any) -> str:
    if isinstance(flags, list):
        return "；".join(str(flag) for flag in flags)
    return str(flags or "")


def _format_prompt_versions(meta: dict[str, Any]) -> str:
    versions = meta.get("prompt_versions") or {}
    if not versions:
        return "未使用（规则演示）" if meta.get("provider") == "demo-rules" else ""
    return "；".join(f"{stage}={version}" for stage, version in versions.items())


def _format_confidence(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return round(float(value), 2)


def _style_header(ws: Any, headers: list[str]) -> None:
    fill = PatternFill("solid", fgColor="E97A35")
    for col_index, header in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_index, value=header)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 28
    ws.freeze_panes = "A2"


def _write_sheet(
    ws: Any,
    headers: list[str],
    rows: list[list[Any]],
    widths: dict[str, int],
    wrap_columns: tuple[str, ...] = (),
) -> None:
    _style_header(ws, headers)
    for row in rows:
        ws.append(row)
    for col_index, header in enumerate(headers, start=1):
        letter = get_column_letter(col_index)
        ws.column_dimensions[letter].width = widths.get(header, 14)
        for row_index in range(2, ws.max_row + 1):
            cell = ws.cell(row=row_index, column=col_index)
            cell.alignment = Alignment(
                vertical="top",
                wrap_text=header in wrap_columns,
            )
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(ws.max_row, 1)}"


def write_review_workbook(queue: dict[str, Any], output_path: Path | str) -> Path:
    """导出人工确认后的工作簿。只应在一个批次全部审核完成后调用。"""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    meta = queue.get("meta") or {}
    items = queue.get("items") or []
    model = f"{meta.get('model', '')}（{meta.get('provider', '')}）" if meta.get("model") else str(meta.get("provider", ""))
    prompt_versions = _format_prompt_versions(meta)

    workbook = Workbook()
    approved_sheet = workbook.active
    approved_sheet.title = "人工确认回复"
    approved_headers = [
        "工单编号",
        "渠道",
        "客户消息",
        "问题分类",
        "优先级",
        "订单号",
        "商品",
        "问题摘要",
        "诉求",
        "回复草稿",
        "复核标记",
        "审核状态",
        "审核人",
        "审核时间",
        "审核备注",
    ]
    approved_rows: list[list[Any]] = []
    all_headers = [
        "工单编号",
        "渠道",
        "客户消息",
        "提供订单号",
        "问题分类",
        "优先级",
        "订单号",
        "商品",
        "问题摘要",
        "诉求",
        "回复草稿",
        "置信度",
        "复核标记",
        "模型",
        "提示词版本",
        "审核状态",
        "审核人",
        "审核时间",
        "审核备注",
    ]
    all_rows: list[list[Any]] = []

    for item in items:
        ticket = item.get("ticket") or {}
        fields = _effective_fields(item)
        review = item.get("review") or {}
        status = review.get("status", "待审核")
        flags = _format_flags(item.get("review_flags"))
        analysis = item.get("analysis") or {}
        row_all = [
            ticket.get("ticket_id", ""),
            ticket.get("channel", ""),
            ticket.get("message", ""),
            ticket.get("provided_order_id", ""),
            fields.get("category", ""),
            fields.get("priority", ""),
            fields.get("order_id", ""),
            fields.get("product", ""),
            fields.get("issue_summary", ""),
            fields.get("requested_action", ""),
            fields.get("reply_draft", ""),
            _format_confidence(analysis.get("confidence")),
            flags,
            model,
            prompt_versions,
            status,
            review.get("reviewer", ""),
            review.get("reviewed_at", ""),
            review.get("note", ""),
        ]
        all_rows.append(row_all)
        if status in APPROVED_STATUSES:
            approved_rows.append(
                [
                    ticket.get("ticket_id", ""),
                    ticket.get("channel", ""),
                    ticket.get("message", ""),
                    fields.get("category", ""),
                    fields.get("priority", ""),
                    fields.get("order_id", ""),
                    fields.get("product", ""),
                    fields.get("issue_summary", ""),
                    fields.get("requested_action", ""),
                    fields.get("reply_draft", ""),
                    flags,
                    status,
                    review.get("reviewer", ""),
                    review.get("reviewed_at", ""),
                    review.get("note", ""),
                ]
            )

    _write_sheet(
        approved_sheet,
        approved_headers,
        approved_rows,
        widths={
            "工单编号": 14,
            "渠道": 12,
            "客户消息": 42,
            "问题分类": 12,
            "优先级": 8,
            "订单号": 20,
            "商品": 16,
            "问题摘要": 34,
            "诉求": 12,
            "回复草稿": 52,
            "复核标记": 36,
            "审核状态": 10,
            "审核人": 12,
            "审核时间": 22,
            "审核备注": 28,
        },
        wrap_columns=("客户消息", "问题摘要", "回复草稿", "复核标记", "审核备注"),
    )
    approved_sheet.sheet_properties.tabColor = "70AD47"

    all_sheet = workbook.create_sheet("全部工单")
    _write_sheet(
        all_sheet,
        all_headers,
        all_rows,
        widths={
            "工单编号": 14,
            "渠道": 12,
            "客户消息": 42,
            "提供订单号": 20,
            "问题分类": 12,
            "优先级": 8,
            "订单号": 20,
            "商品": 16,
            "问题摘要": 34,
            "诉求": 12,
            "回复草稿": 52,
            "置信度": 9,
            "复核标记": 36,
            "模型": 24,
            "提示词版本": 22,
            "审核状态": 10,
            "审核人": 12,
            "审核时间": 22,
            "审核备注": 28,
        },
        wrap_columns=("客户消息", "问题摘要", "回复草稿", "复核标记", "审核备注"),
    )
    all_sheet.sheet_properties.tabColor = "5B9BD5"

    info_sheet = workbook.create_sheet("运行信息")
    info_rows: list[list[Any]] = []
    statuses: dict[str, int] = {}
    for item in items:
        status = (item.get("review") or {}).get("status", "待审核")
        statuses[status] = statuses.get(status, 0) + 1
    usage = meta.get("token_usage") or {}
    cost = meta.get("estimated_cost")
    cost_text = (
        f"{cost:.6f} {meta.get('price_currency', 'CNY')}" if isinstance(cost, (int, float)) else "未统计（未配置单价或非 LLM 模式）"
    )
    info_rows.extend(
        [
            [datetime.now().astimezone().isoformat(timespec="seconds"), "导出时间"],
            [meta.get("created_at", ""), "分析时间"],
            [meta.get("provider", ""), "后端"],
            [meta.get("model", ""), "模型"],
            [prompt_versions or "未使用（规则演示）", "提示词版本"],
            [meta.get("total_tickets", len(items)), "工单总数"],
            [statuses.get("已确认", 0), "已确认（未改动）"],
            [statuses.get("已修改", 0), "已修改并通过"],
            [statuses.get("已退回", 0), "已退回/不回复"],
            [statuses.get("待审核", 0), "待审核"],
            [usage.get("input_tokens"), "输入 Token 合计"],
            [usage.get("output_tokens"), "输出 Token 合计"],
            [cost_text, "估算费用"],
            [meta.get("note", ""), "后端说明"],
            ["本文件中的“人工确认回复”只包含经人工确认或修改通过的草稿，不会自动发送。", "重要说明"],
            ["模型输出可能出错；回复须由人工核对事实与店铺政策后再发送。", "风险提示"],
            ["示例输入中的店铺政策为占位文本，上线前需替换 config/store_policy.md。", "配置提示"],
        ]
    )
    info_sheet.append(["值", "项目"])
    _style_header(info_sheet, ["值", "项目"])
    for row in info_rows:
        info_sheet.append(row)
    info_sheet.column_dimensions["A"].width = 78
    info_sheet.column_dimensions["B"].width = 20
    for row_index in range(2, info_sheet.max_row + 1):
        for col_index in (1, 2):
            info_sheet.cell(row=row_index, column=col_index).alignment = Alignment(
                vertical="top", wrap_text=True
            )
    info_sheet.sheet_properties.tabColor = "A5A5A5"

    workbook.save(output_path)
    return output_path


def workbook_summary(path: Path | str) -> dict[str, int]:
    """测试/自检辅助：统计导出文件中两个数据表的行数（不含表头）。"""
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        return {
            sheet.title: max(sheet.max_row - 1, 0)
            for sheet in workbook.worksheets
        }
    finally:
        workbook.close()
