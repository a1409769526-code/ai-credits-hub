"""本地看板 HTTP 服务（http.server，无第三方依赖）。

- GET  /             看板页面（服务端渲染，令牌写在 <meta> 中）
- GET  /api/state    全量状态 JSON
- GET  /api/insights 临期清单 / 领取统计 / 调度计划 JSON（只读）
- GET  /healthz      健康检查
- POST /api/claim            {tool_id, claimed: true|false}  标记已领 / 撤销
- POST /api/balance          {tool_id, amount}               更新余额
- POST /api/open             {tool_id}                       打开客户端
- POST /api/attention/clear  {tool_id}                       清除“需手动处理”

安全：默认只监听 127.0.0.1；校验 Host（防 DNS 重绑定）；POST 需要 Origin 同源且携带
每次启动随机生成的令牌（防跨站请求伪造）；响应不设置任何 CORS 头。
"""
from __future__ import annotations

import hmac
import json
import logging
import secrets
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from . import TOKEN_HEADER, __version__
from .hub import Hub, parse_amount
from .page import render_page
from .planning import build_plan
from .redact import redact, redact_obj
from .stats import build_stats

log = logging.getLogger("aich")
MAX_BODY = 32 * 1024   # 允许的 JSON 请求体上限
READ_CAP = 64 * 1024    # 超限时最多读取并丢弃的大小，超过则直接断开
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self' data:",
    "X-Frame-Options": "DENY",
}
MUTATING_PATHS = ("/api/claim", "/api/balance", "/api/open", "/api/attention/clear")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass
class Response:
    status: int = 200
    content_type: str = "application/json; charset=utf-8"
    body: bytes = b""


def json_response(payload: Any, status: int = 200) -> Response:
    body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    return Response(status, "application/json; charset=utf-8", body)


def error_response(status: int, code: str, message: str) -> Response:
    return json_response({"ok": False, "error": {"code": code, "message": message}}, status)


def _tool_id(payload: dict[str, Any]) -> str:
    tool_id = str(payload.get("tool_id") or "").strip()
    if not tool_id:
        raise ApiError(400, "bad_request", "缺少 tool_id")
    return tool_id


def build_insights(hub: Hub) -> dict[str, Any]:
    """看板附加数据（全部只读）：临期清单、领取统计、调度计划。"""
    return {"ok": True, "expiry": hub.expiry_list(), "stats": build_stats(hub), "plan": build_plan(hub)}


def _insights_or_error(hub: Hub) -> dict[str, Any]:
    try:
        return build_insights(hub)
    except Exception as exc:  # 附加面板读取出错不应拖垮整个看板；页面与接口都给出可见的错误状态
        return {"ok": False, "error": redact(f"{type(exc).__name__}: {exc}")}


def handle_get(hub: Hub, path: str, token: str = "") -> Response:
    """GET 路由（纯函数，便于测试）。"""
    path = urlsplit(path).path
    if path in ("/", "/index.html"):
        insights = _insights_or_error(hub)
        body = render_page(hub.snapshot(), token, insights).encode("utf-8")
        return Response(200, "text/html; charset=utf-8", body)
    if path == "/api/insights":
        insights = _insights_or_error(hub)
        if not insights.get("ok", True):
            return error_response(500, "insights_failed", insights.get("error", "读取失败"))
        return json_response(redact_obj(insights))
    if path == "/api/state":
        return json_response(hub.snapshot())
    if path == "/healthz":
        return json_response({"ok": True, "version": __version__})
    if path == "/favicon.ico":
        return Response(204, "image/x-icon", b"")
    return error_response(404, "not_found", "页面或接口不存在")


def handle_post(hub: Hub, path: str, payload: dict[str, Any] | None = None) -> Response:
    """POST 路由（纯函数，便于测试）。业务失败以 ok=false 返回，不抛 500。"""
    path = urlsplit(path).path
    payload = payload or {}
    if path not in MUTATING_PATHS:
        raise ApiError(404, "not_found", "接口不存在")
    tool_id = _tool_id(payload)
    try:
        if path == "/api/claim":
            claimed = payload.get("claimed", True)
            if not isinstance(claimed, bool):
                raise ApiError(400, "bad_request", "claimed 必须是 true/false")
            if claimed:
                status, changed = hub.mark_claimed(tool_id, source="web")
                message = f"{status['name']}：已标记领取 +{status['daily_amount']}" if changed else f"{status['name']}：本轮已标记过"
            else:
                removed = hub.unclaim(tool_id)
                message = f"已撤销标记（移除 {removed} 条记录）" if removed else "本轮没有可撤销的记录"
            status = hub.status(tool_id)
            return json_response({"ok": True, "message": message, "tool": status})

        if path == "/api/balance":
            try:
                amount = parse_amount(payload.get("amount"))
            except ValueError as exc:
                raise ApiError(400, "bad_amount", str(exc)) from exc
            status = hub.set_balance(tool_id, amount, unit=payload.get("unit") or None)
            return json_response({"ok": True, "message": f"{status['name']}：余额已更新为 {amount}", "tool": status})

        if path == "/api/open":
            return json_response(hub.open(tool_id))

        if path == "/api/attention/clear":
            status = hub.clear_attention(tool_id)
            return json_response({"ok": True, "message": f"{status['name']}：已确认手动处理完成", "tool": status})
    except KeyError:
        raise ApiError(404, "unknown_tool", f"未知工具：{tool_id}") from None
    raise ApiError(404, "not_found", "接口不存在")


def _host_allowed(host_header: str) -> bool:
    host = host_header.strip().lower()
    if host.startswith("["):
        host = host[1:].split("]", 1)[0]
    elif host.count(":") == 1:
        host = host.rsplit(":", 1)[0]
    return host in ("127.0.0.1", "localhost", "::1")


def _same_origin(origin: str, host_header: str) -> bool:
    parts = urlsplit(origin)
    return parts.scheme in ("http", "https") and parts.netloc.lower() == host_header.strip().lower()


class _RequestHandler(BaseHTTPRequestHandler):
    server_version = f"AICH/{__version__}"
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._dispatch("HEAD")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def _dispatch(self, method: str) -> None:
        try:
            response = self._route(method)
        except ApiError as exc:
            response = error_response(exc.status, exc.code, exc.message)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            log.exception("处理请求失败：%s %s", method, self.path)
            response = error_response(500, "internal_error", "服务器内部错误，请查看日志")
        try:
            self._send(method, response)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _route(self, method: str) -> Response:
        app = self.server.aich  # type: ignore[attr-defined]
        path = urlsplit(self.path).path
        if app.is_loopback and not _host_allowed(self.headers.get("Host", "")):
            return error_response(403, "forbidden_host", "仅允许通过 127.0.0.1 / localhost 访问")
        if method in ("GET", "HEAD"):
            return handle_get(app.hub, self.path, app.token)
        payload = self._read_json()  # 先读完请求体，避免带未读数据关闭连接时触发 RST
        origin = self.headers.get("Origin")
        if origin and not _same_origin(origin, self.headers.get("Host", "")):
            return error_response(403, "forbidden_origin", "拒绝跨站请求")
        token = self.headers.get(TOKEN_HEADER, "")
        if not token or not hmac.compare_digest(token, app.token):
            return error_response(403, "forbidden_token", "缺少或错误的请求令牌，请从看板页面发起操作")
        return handle_post(app.hub, self.path, payload)

    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "bad_request", "Content-Length 无效") from None
        if length > MAX_BODY:
            if length <= READ_CAP:
                self.rfile.read(length)  # 读完丢弃，连接可正常复用/关闭
            raise ApiError(413, "payload_too_large", "请求体过大")
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return {}
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "bad_json", "请求体必须是 JSON") from None
        if not isinstance(payload, dict):
            raise ApiError(400, "bad_json", "请求体必须是 JSON 对象")
        return payload

    def _send(self, method: str, response: Response) -> None:
        if response.status >= 400:
            self.close_connection = True  # 出错时请求体可能未读完，直接关闭连接更安全
        self.send_response(response.status)
        self.send_header("Content-Type", response.content_type)
        if response.status != 204:
            self.send_header("Content-Length", str(len(response.body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        self.end_headers()
        if method != "HEAD" and response.body:
            self.wfile.write(response.body)

    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug("%s %s", self.address_string(), fmt % args)


class DashboardServer:
    def __init__(self, hub: Hub, host: str = "127.0.0.1", port: int = 8765, token: str | None = None):
        self.hub = hub
        self.host = host
        self.token = token or secrets.token_urlsafe(24)
        self.is_loopback = host in ("127.0.0.1", "localhost", "::1")
        self.httpd = ThreadingHTTPServer((host, port), _RequestHandler)
        self.httpd.daemon_threads = True
        self.httpd.aich = self  # type: ignore[attr-defined]

    @property
    def port(self) -> int:
        return int(self.httpd.server_address[1])

    @property
    def url(self) -> str:
        host = self.host
        if host in ("", "0.0.0.0"):
            host = "127.0.0.1"
        elif host == "::":
            host = "[::1]"
        elif ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"http://{host}:{self.port}/"

    def serve_forever(self) -> None:
        self.httpd.serve_forever()

    def shutdown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
