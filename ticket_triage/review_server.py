"""本地人工审核台 HTTP 服务（仅标准库 + 已有 openpyxl 导出）。"""

from __future__ import annotations

import json
import secrets
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .paths import WEB_DIR
from .review_state import ReviewError, ReviewStore


class ReviewHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def make_handler(store: ReviewStore, token: str, html_path: Path) -> type[BaseHTTPRequestHandler]:
    class ReviewRequestHandler(BaseHTTPRequestHandler):
        server_version = "TicketTriageReview/0.1"

        # 不把本地请求日志刷到终端；保留错误路径的输出即可。
        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
            return

        def _send_bytes(
            self,
            status: int,
            body: bytes,
            content_type: str,
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _send_json(self, status: int, payload: Any) -> None:
            self._send_bytes(status, _json_bytes(payload), "application/json; charset=utf-8")

        def _send_error_json(self, status: int, message: str) -> None:
            self._send_json(status, {"error": message})

        def _authorized(self) -> bool:
            supplied = self.headers.get("X-Review-Token", "")
            return bool(supplied) and secrets.compare_digest(supplied, token)

        def _read_json_body(self) -> dict[str, Any]:
            raw_length = self.headers.get("Content-Length")
            if raw_length is None:
                raise ReviewError("请求缺少 Content-Length")
            try:
                length = int(raw_length)
            except ValueError as exc:
                raise ReviewError("Content-Length 不合法") from exc
            if length <= 0:
                raise ReviewError("请求体为空")
            if length > 1_000_000:
                raise ReviewError("请求体过大")
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ReviewError("请求体不是合法 JSON") from exc
            if not isinstance(data, dict):
                raise ReviewError("请求体必须是 JSON 对象")
            return data

        def do_OPTIONS(self) -> None:  # noqa: N802
            # 本地单页应用不需要跨域；不返回 CORS 许可头。
            self._send_error_json(405, "不支持跨域请求")

        def do_HEAD(self) -> None:  # noqa: N802
            self._handle_get()

        def do_GET(self) -> None:  # noqa: N802
            self._handle_get()

        def _handle_get(self) -> None:
            path = self.path.split("?", 1)[0]
            try:
                if path == "/":
                    page = html_path.read_text(encoding="utf-8")
                    page = page.replace("__REVIEW_TOKEN__", token)
                    self._send_bytes(
                        200,
                        page.encode("utf-8"),
                        "text/html; charset=utf-8",
                        extra_headers={
                            "Content-Security-Policy": (
                                "default-src 'self'; "
                                "script-src 'self' 'unsafe-inline'; "
                                "style-src 'self' 'unsafe-inline'; "
                                "connect-src 'self'; "
                                "img-src 'self' data:; "
                                "base-uri 'none'; form-action 'self'"
                            )
                        },
                    )
                    return
                if path == "/favicon.ico":
                    self._send_bytes(204, b"", "image/x-icon")
                    return
                if path.startswith("/api/") and not self._authorized():
                    self._send_error_json(401, "未授权：请从本机审核台页面操作")
                    return
                if path == "/api/queue":
                    self._send_json(200, store.snapshot())
                    return
                if path == "/api/download":
                    try:
                        data = store.read_export()
                    except ReviewError as exc:
                        self._send_error_json(404, str(exc))
                        return
                    filename = store.output_path.name if store.output_path else "reviewed_tickets.xlsx"
                    ascii_fallback = "reviewed_tickets.xlsx"
                    disposition = (
                        f'attachment; filename="{ascii_fallback}"; '
                        f"filename*=UTF-8''{quote(filename)}"
                    )
                    self._send_bytes(
                        200,
                        data,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        extra_headers={"Content-Disposition": disposition},
                    )
                    return
                self._send_error_json(404, "接口不存在")
            except Exception as exc:  # noqa: BLE001 - 本地服务应返回 JSON 而不是断连
                traceback.print_exc()
                self._send_error_json(500, f"服务端错误：{type(exc).__name__}")

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if not path.startswith("/api/"):
                self._send_error_json(404, "接口不存在")
                return
            if not self._authorized():
                self._send_error_json(401, "未授权：请从本机审核台页面操作")
                return
            try:
                if path == "/api/review":
                    data = self._read_json_body()
                    try:
                        item = store.record_review(
                            ticket_id=str(data.get("ticket_id", "")),
                            decision=str(data.get("decision", "")),
                            reviewer=str(data.get("reviewer", "")),
                            fields=data.get("fields") if isinstance(data.get("fields"), dict) else {},
                            note=str(data.get("note", "")),
                        )
                    except ReviewError as exc:
                        self._send_error_json(400, str(exc))
                        return
                    self._send_json(200, {"ok": True, "item": item, "progress": store.progress()})
                    return
                if path == "/api/export":
                    try:
                        result = store.export()
                    except ReviewError as exc:
                        self._send_error_json(400, str(exc))
                        return
                    self._send_json(200, {"ok": True, "result": result, "progress": store.progress()})
                    return
                self._send_error_json(404, "接口不存在")
            except ReviewError as exc:
                self._send_error_json(400, str(exc))
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                self._send_error_json(500, f"服务端错误：{type(exc).__name__}")

    return ReviewRequestHandler


def create_server(
    store: ReviewStore,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    web_dir: Path | None = None,
) -> ReviewHTTPServer:
    html_path = (web_dir or WEB_DIR) / "index.html"
    if not html_path.is_file():
        raise FileNotFoundError(f"找不到审核台页面：{html_path}")
    token = secrets.token_urlsafe(24)
    handler = make_handler(store, token, html_path)
    server = ReviewHTTPServer((host, port), handler)
    setattr(server, "review_token", token)
    setattr(server, "review_store", store)
    return server


def serve_review(
    queue_path: Path | str,
    output_path: Path | str,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> None:
    store = ReviewStore.from_file(queue_path, output_path)
    server = create_server(store, host=host, port=port)
    actual_port = server.server_address[1]
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{display_host}:{actual_port}/"
    print(f"人工审核台已启动：{url}")
    print(f"待审核 {store.progress()['pending']} / 共 {store.progress()['total']} 条。按 Ctrl+C 停止服务。")
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("警告：服务没有绑定在本机回环地址上，同一网络内的其他设备可能访问到工单内容。")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001 - 浏览器打开失败不影响服务本身
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止审核台。")
    finally:
        server.server_close()
