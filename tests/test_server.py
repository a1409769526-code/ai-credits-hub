"""看板：页面渲染核心逻辑、API 处理函数、真实 HTTP 往返与访问控制。"""
from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest

try:
    from .helpers import discover, make_hub
except ImportError:  # pragma: no cover
    from helpers import discover, make_hub

discover()

from app import TOKEN_HEADER  # noqa: E402
from app.adapters import BaseAdapter, register, unregister  # noqa: E402
from app.page import render_page  # noqa: E402
from app.server import ApiError, DashboardServer, handle_get, handle_post  # noqa: E402

TOKEN = "test-token"


class ApiHandlerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.hub = make_hub(self.tmp.name)

    # ---- 页面渲染 --------------------------------------------------------
    def test_page_renders_all_tools_and_token(self):
        response = handle_get(self.hub, "/", token=TOKEN)
        self.assertEqual(response.status, 200)
        self.assertTrue(response.content_type.startswith("text/html"))
        page = response.body.decode("utf-8")
        for needle in ("WorkBuddy", "Qoder 国内版", "Trae 国内版", f'content="{TOKEN}"', 'data-claim="workbuddy"', "Buddy Station", "Rewards center", "Daily Check-in", "10:00"):
            self.assertIn(needle, page)
        self.assertIn('data-countdown data-target="2026-12-22T10:00:00"', page)  # Qoder 下次刷新

    def test_page_escapes_dynamic_text(self):
        class Evil(BaseAdapter):
            id = "evil"
            name = "<script>alert(1)</script>"
            daily_amount = 1
            claim_steps = ("<img src=x onerror=alert(2)>",)

        register(Evil)
        self.addCleanup(unregister, "evil")
        page = handle_get(self.hub, "/", token=TOKEN).body.decode("utf-8")
        self.assertNotIn("<script>alert(1)", page)
        self.assertNotIn("<img src=x", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertIn("&lt;img src=x onerror=alert(2)&gt;", page)

    def test_page_reflects_state(self):
        self.hub.mark_claimed("workbuddy", source="web")
        self.hub.set_balance("qoder-cn", 350)
        self.hub.store.set_attention("trae-cn", {"reason": "need_captcha", "message": "请完成验证码"})
        page = render_page(self.hub.snapshot(), TOKEN)
        self.assertIn("已领 ✓", page)
        self.assertIn('data-unclaim="workbuddy"', page)
        self.assertNotIn('data-claim="workbuddy"', page)
        self.assertIn("350", page)
        self.assertIn("需处理", page)
        self.assertIn("请完成验证码", page)
        self.assertIn('data-attention-clear="trae-cn"', page)
        self.assertIn("已标记领取", page)  # 事件面板
        self.assertIn('data-balance="qoder-cn"', page)
        self.assertIn("未配置启动命令", page)

    def test_page_shows_config_missing_notice(self):
        self.hub.config.exists = False
        page = handle_get(self.hub, "/", token=TOKEN).body.decode("utf-8")
        self.assertIn("python3 -m app init", page)

    # ---- GET API ---------------------------------------------------------
    def test_state_endpoint(self):
        response = handle_get(self.hub, "/api/state")
        self.assertEqual(response.status, 200)
        data = json.loads(response.body.decode("utf-8"))
        self.assertEqual(len(data["tools"]), 4)
        self.assertEqual(data["summary"]["total"], 4)
        self.assertIn("schedule", data)
        self.assertIn("events", data)

    def test_healthz_and_unknown_route(self):
        self.assertEqual(handle_get(self.hub, "/healthz").status, 200)
        self.assertEqual(handle_get(self.hub, "/nope").status, 404)
        self.assertEqual(handle_get(self.hub, "/api/state?x=1").status, 200)

    # ---- POST API --------------------------------------------------------
    def test_post_claim_and_unclaim(self):
        response = handle_post(self.hub, "/api/claim", {"tool_id": "workbuddy", "claimed": True})
        self.assertEqual(response.status, 200)
        self.assertTrue(json.loads(response.body.decode("utf-8"))["ok"])
        status = self.hub.status("workbuddy")
        self.assertTrue(status["claimed"])
        self.assertEqual(status["claimed_source"], "web")
        response = handle_post(self.hub, "/api/claim", {"tool_id": "workbuddy", "claimed": False})
        self.assertTrue(json.loads(response.body.decode("utf-8"))["ok"])
        self.assertFalse(self.hub.status("workbuddy")["claimed"])

    def test_post_claim_rejects_non_bool(self):
        with self.assertRaises(ApiError) as ctx:
            handle_post(self.hub, "/api/claim", {"tool_id": "workbuddy", "claimed": "yes"})
        self.assertEqual(ctx.exception.status, 400)
        self.assertFalse(self.hub.status("workbuddy")["claimed"])

    def test_post_balance(self):
        response = handle_post(self.hub, "/api/balance", {"tool_id": "qoder-cn", "amount": "350"})
        self.assertEqual(response.status, 200)
        self.assertEqual(self.hub.status("qoder-cn")["balance"], 350)
        with self.assertRaises(ApiError) as ctx:
            handle_post(self.hub, "/api/balance", {"tool_id": "qoder-cn", "amount": "abc"})
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(self.hub.status("qoder-cn")["balance"], 350)  # 非法输入不覆盖旧值

    def test_post_open_without_config_is_not_an_error(self):
        response = handle_post(self.hub, "/api/open", {"tool_id": "trae-cn"})
        self.assertEqual(response.status, 200)
        data = json.loads(response.body.decode("utf-8"))
        self.assertFalse(data["ok"])
        self.assertEqual(data["kind"], "not_configured")
        self.assertIn("launch_command", data["message"])

    def test_post_attention_clear(self):
        self.hub.store.set_attention("trae-cn", {"reason": "need_login", "message": "x"})
        response = handle_post(self.hub, "/api/attention/clear", {"tool_id": "trae-cn"})
        self.assertEqual(response.status, 200)
        self.assertIsNone(self.hub.status("trae-cn")["attention"])

    def test_post_errors(self):
        for path, payload, status in [
            ("/api/claim", {"tool_id": "nope"}, 404),
            ("/api/claim", {}, 400),
            ("/api/balance", {"tool_id": "nope", "amount": 1}, 404),
            ("/api/open", {"tool_id": ""}, 400),
            ("/api/unknown", {"tool_id": "workbuddy"}, 404),
        ]:
            with self.subTest(path=path, payload=payload), self.assertRaises(ApiError) as ctx:
                handle_post(self.hub, path, payload)
            self.assertEqual(ctx.exception.status, status)


class HttpRoundTripTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.hub = make_hub(self.tmp.name)
        self.server = DashboardServer(self.hub, "127.0.0.1", 0, token=TOKEN)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._shutdown)

    def _shutdown(self):
        self.server.shutdown()
        self.thread.join(timeout=5)

    def _request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        request_headers = dict(headers or {})
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")
            request_headers["Content-Length"] = str(len(payload))
        try:
            connection.request(method, path, body=payload, headers=request_headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_url_property(self):
        self.assertEqual(self.server.url, f"http://127.0.0.1:{self.server.port}/")

    def test_get_page_over_http(self):
        status, headers, body = self._request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        self.assertIn("WorkBuddy".encode("utf-8"), body)
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(int(headers["Content-Length"]), len(body))

    def test_get_state_and_health_over_http(self):
        status, _, body = self._request("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(body.decode("utf-8"))["tools"]), 4)
        self.assertEqual(self._request("GET", "/healthz")[0], 200)
        self.assertEqual(self._request("GET", "/favicon.ico")[0], 204)
        self.assertEqual(self._request("GET", "/missing")[0], 404)

    def test_head_request(self):
        status, headers, body = self._request("HEAD", "/")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")
        self.assertGreater(int(headers["Content-Length"]), 0)

    def test_post_without_token_is_rejected(self):
        for headers in ({}, {TOKEN_HEADER: "wrong"}):
            status, _, _ = self._request("POST", "/api/claim", {"tool_id": "workbuddy"}, headers)
            self.assertEqual(status, 403)
        self.assertFalse(self.hub.status("workbuddy")["claimed"])

    def test_post_with_foreign_origin_is_rejected(self):
        status, _, _ = self._request(
            "POST", "/api/claim", {"tool_id": "workbuddy"}, {TOKEN_HEADER: TOKEN, "Origin": "http://evil.example"}
        )
        self.assertEqual(status, 403)
        self.assertFalse(self.hub.status("workbuddy")["claimed"])

    def test_post_with_token_succeeds(self):
        status, _, body = self._request(
            "POST", "/api/claim", {"tool_id": "workbuddy", "claimed": True}, {TOKEN_HEADER: TOKEN}
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body.decode("utf-8"))["ok"])
        self.assertTrue(self.hub.status("workbuddy")["claimed"])

    def test_post_with_same_origin_header_succeeds(self):
        headers = {TOKEN_HEADER: TOKEN, "Origin": f"http://127.0.0.1:{self.server.port}"}
        status, _, _ = self._request("POST", "/api/balance", {"tool_id": "workbuddy", "amount": 5}, headers)
        self.assertEqual(status, 200)
        self.assertEqual(self.hub.status("workbuddy")["balance"], 5)

    def test_bad_host_header_is_rejected(self):
        status, _, _ = self._request("GET", "/api/state", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)
        status, _, _ = self._request("GET", "/api/state", headers={"Host": "localhost"})
        self.assertEqual(status, 200)

    def test_invalid_json_body_is_bad_request(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        try:
            raw = b"not json"
            connection.request(
                "POST", "/api/claim", body=raw, headers={TOKEN_HEADER: TOKEN, "Content-Length": str(len(raw))}
            )
            response = connection.getresponse()
            self.assertEqual(response.status, 400)
            response.read()
        finally:
            connection.close()

    def test_oversized_body_is_rejected(self):
        status, _, body = self._request("POST", "/api/claim", {"tool_id": "workbuddy", "pad": "x" * 40000}, {TOKEN_HEADER: TOKEN})
        self.assertEqual(status, 413)
        self.assertEqual(json.loads(body.decode("utf-8"))["error"]["code"], "payload_too_large")
        self.assertFalse(self.hub.status("workbuddy")["claimed"])


if __name__ == "__main__":
    unittest.main()
