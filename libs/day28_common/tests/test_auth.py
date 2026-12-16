"""JWT, ma trận quyền và cách đọc lỗi của tool."""
import unittest
from types import SimpleNamespace

from .support import bad_tokens, claims, SECRET

import jwt

from day28_common import auth, mcp_client

# Chép tay từ bảng trong docs/API-SPEC.md, không suy ra từ mã, để test phát hiện khi bảng trong mã lệch đặc tả.
MATRIX = {
    "describe_dataset": "viewer analyst admin research", "read_crm": "viewer analyst admin", "read_erp": "analyst admin",
    "query_gold": "viewer analyst admin", "get_lineage": "viewer analyst admin", "search_documents": "viewer analyst admin research",
    "get_document": "viewer analyst admin research", "create_credit_request": "analyst admin", "run_python": "viewer analyst admin",
    "ask_research_agent": "analyst admin",
}


class Auth(unittest.TestCase):
    def test_matrix(self):
        self.assertEqual(set(auth.TOOL_ROLES), set(MATRIX))
        for tool, roles in MATRIX.items():
            for role in ("viewer", "analyst", "admin", "research"):
                self.assertEqual(auth.allowed(role, tool), role in roles.split(), (tool, role))
        for role, tool in (("admin", "tool_la"), ("ADMIN", "read_erp"), ("", "read_crm"), (None, "read_crm")):
            self.assertFalse(auth.allowed(role, tool))

    def test_document_roles(self):
        self.assertEqual([len(auth.DOCUMENT_ROLES[role]) for role in ("viewer", "analyst", "admin")], [1, 2, 3])
        self.assertEqual(auth.DOCUMENT_ROLES["research"], ("viewer",))

    def test_round_trip(self):
        for role in auth.ROLES:
            found = auth.verify(auth.issue("an", role, 120))
            self.assertEqual((found["iss"], found["sub"], found["role"], found["exp"] - found["iat"]), ("vin-day28", "an", role, 120))
        with self.assertRaises(ValueError):
            auth.issue("an", "root", 60)

    def test_bad_tokens(self):
        for label, token in bad_tokens().items():
            with self.subTest(label), self.assertRaises(auth.Unauthorized) as caught:
                auth.verify(token)
            self.assertEqual(caught.exception.reason, "expired" if label == "hết hạn" else "invalid", label)

    def test_unknown_role_is_forbidden(self):
        for role in ("root", "Admin", ["admin"], 1):
            with self.assertRaises(auth.Forbidden):
                auth.verify(jwt.encode(claims(role=role), SECRET, "HS256"))

    def test_bearer(self):
        self.assertEqual(auth.bearer("bearer abc"), "abc")
        for header in (None, "", "Bearer", "Bearer ", "Basic abc", "abc"):
            with self.assertRaises(auth.Unauthorized):
                auth.bearer(header)


class ReadResult(unittest.TestCase):
    def result(self, text, is_error=False, structured=None):
        return SimpleNamespace(content=[SimpleNamespace(text=text)], is_error=is_error, structured_content=structured)

    def test_error_inside_http_200(self):
        self.assertEqual(mcp_client.read(self.result('{"a": 1}')), {"a": 1})
        with self.assertRaises(mcp_client.ToolCallError) as caught:
            mcp_client.read(self.result('{"error": {"code": "forbidden", "message": "không được"}}', True))
        self.assertEqual(caught.exception.code, "forbidden")

    def test_gateway_error_text_is_not_repeated(self):
        with self.assertRaises(mcp_client.ToolCallError) as caught:
            mcp_client.read(self.result("HTTPStatusError: 401 for url http://mcp-data:8000/mcp", True))
        self.assertEqual(caught.exception.code, "gateway")
        self.assertNotIn("mcp-data", str(caught.exception))

    def test_traceparent(self):
        good = f"00-{'a' * 32}-{'b' * 16}-01"
        self.assertEqual(mcp_client.traceparent(good), good)
        for value in (None, "", "x", good + "\r\nx: y"):
            self.assertNotEqual(mcp_client.traceparent(value), value)


if __name__ == "__main__":
    unittest.main()
