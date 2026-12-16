"""Đăng nhập, thứ tự kiểm quyền và header gửi tới gateway. Gateway được thay bằng bản giả."""
import unittest
from unittest.mock import AsyncMock, patch

from day28_common.tests.support import METRICS, SECRET, bad_tokens, claims

import jwt
from fastapi.testclient import TestClient

from agent_api import gateway, main
from day28_common import auth
from day28_common.mcp_client import ToolCallError

client = TestClient(main.app)


class AgentApi(unittest.TestCase):
    def call(self, tool, role="analyst", args=None, side_effect=None, token=None, **body):
        with patch.object(gateway.mcp_client, "call_tool", AsyncMock(return_value={"x": 1}, side_effect=side_effect)) as self.sent:
            headers = {"Authorization": f"Bearer {token or auth.issue('an', role, 60)}", "x-role": "admin"}
            return client.post("/tools/call", headers=headers, json={"tool": tool, "args": args or {}, **body})

    def test_login(self):
        login = lambda **body: client.post("/auth/login", json=body)  # noqa: E731
        for name in ("analyst", "viewer"):
            response = login(username=name, password=f"mat-khau-{name}", role="admin")
            self.assertEqual(set(response.json()), {"access_token", "token_type", "role"})
            found = auth.verify(response.json()["access_token"])
            self.assertEqual((response.json()["role"], found["role"], found["sub"]), (name, name, name))
        for name, password in (("analyst", "mat-khau-viewer"), ("viewer", ""), ("admin", "mat-khau-analyst"), ("research", "x"), ("analyst", "mật khẩu")):
            self.assertEqual(login(username=name, password=password).status_code, 401)
        self.assertEqual(login(username="analyst").status_code, 422)

    def test_tokens(self):
        for label, token in bad_tokens().items():
            self.assertEqual(self.call("read_crm", token=token).status_code, 401, label)
            self.sent.assert_not_called()
        self.assertEqual(client.post("/tools/call", json={"tool": "read_crm"}).status_code, 401)
        self.assertEqual(self.call("read_crm", token=jwt.encode(claims(role="root"), SECRET, "HS256")).status_code, 403)

    def test_matrix_before_forwarding(self):
        for tool, roles in auth.TOOL_ROLES.items():
            for role in auth.ROLES:
                response = self.call(tool, role)
                if role not in roles:
                    self.assertEqual((response.status_code, self.sent.call_count), (403, 0), (tool, role))
                elif tool in gateway.SERVERS and tool != "create_credit_request":
                    self.assertEqual((response.status_code, response.json()), (200, {"tool": tool, "result": {"x": 1}}))
                else:
                    self.assertEqual((response.status_code, self.sent.call_count), (409 if tool == "create_credit_request" else 501, 0), (tool, role))
        for name in ("tool_la", "mcp_data-read_crm", "http://mcp-data:8000/mcp"):
            self.assertEqual((self.call(name).status_code, self.sent.call_count), (404, 0))

    def test_headers_to_gateway(self):
        token = auth.issue("an", "viewer", 60)
        self.call("search_documents", token=token, args={"query": "x"})
        url, headers, name, arguments, _ = self.sent.call_args.args
        self.assertEqual((url, name, arguments), ("http://litellm:4000/mcp", "mcp_knowledge-search_documents", {"query": "x"}))
        self.assertEqual((headers["Authorization"], headers["x-mcp-mcp_knowledge-authorization"]), ("Bearer sk-unit", f"Bearer {token}"))
        self.assertEqual([key for key, value in headers.items() if token in value], ["x-mcp-mcp_knowledge-authorization"])

    def test_tool_errors(self):
        for code, status in (("forbidden", 403), ("not_found", 404), ("conflict", 409), ("invalid_argument", 422), ("unavailable", 503), ("timeout", 504), ("gateway", 502)):
            response = self.call("read_crm", side_effect=ToolCallError(code, "lý do"))
            self.assertEqual((response.status_code, response.json()["detail"]), (status, {"code": code, "message": "lý do"}))

    def test_metrics(self):
        self.call("read_erp", "viewer")
        self.assertEqual(client.get("/metrics").status_code, 401)
        text = client.get("/metrics", headers={"Authorization": f"Bearer {METRICS}"}).text
        self.assertRegex(text, r'day28_agent_tool_denied_total\{role="viewer",tool="read_erp"\} [1-9]')
        self.assertEqual(client.get("/health").json(), {"status": "ok"})


if __name__ == "__main__":
    unittest.main()
