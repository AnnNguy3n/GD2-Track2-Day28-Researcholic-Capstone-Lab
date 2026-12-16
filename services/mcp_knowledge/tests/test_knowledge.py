"""Điều kiện quyền phải nằm trong truy vấn gửi tới Qdrant, trước khi Qdrant chọn kết quả."""
import unittest
from unittest.mock import patch

from day28_common.tests.support import mcp_call

from day28_common import auth
from mcp_knowledge import main

PAYLOAD = {"doc_id": "DOC-OPS-01", "title": "Tiêu đề", "category": "ops", "min_role": "viewer", "content": "Nội dung", "revision": "x"}


class Knowledge(unittest.TestCase):
    def call(self, name, arguments, role, points=(PAYLOAD,)):
        self.sent = []

        async def post(what, url, headers, body):
            self.sent.append((url, body))
            if url.endswith("/v1/embeddings"):
                return {"data": [{"embedding": [0.1] * 384}]}
            return {"result": {"points": [{"payload": payload, "score": 0.5} for payload in points]}}

        with patch.object(main, "post", post):
            result = mcp_call(main.build("mcp-knowledge", "", [main.search_documents, main.get_document]),
                              lambda client: client.call_tool(name, arguments), auth.issue("an", role, 60))
        return result.is_error, result.structured_content

    def test_filter_sent_to_qdrant(self):
        roles = {"viewer": ["viewer"], "research": ["viewer"], "analyst": ["viewer", "analyst"], "admin": ["viewer", "analyst", "admin"]}
        for role, expected in roles.items():
            self.assertFalse(self.call("search_documents", {"query": "hạn mức", "top_k": 1, "category": "credit"}, role)[0])
            url, body = self.sent[-1]
            self.assertTrue(url.endswith("/collections/docs/points/query"))
            self.assertEqual(body["filter"], {"must": [{"key": "min_role", "match": {"any": expected}}, {"key": "category", "match": {"value": "credit"}}]})
            self.assertEqual(body["limit"], 1)
            self.call("get_document", {"doc_id": "DOC-OPS-01"}, role)
            self.assertEqual(self.sent[-1][1]["filter"]["must"], [{"key": "min_role", "match": {"any": expected}}, {"key": "doc_id", "match": {"value": "DOC-OPS-01"}}])

    def test_result(self):
        body = self.call("search_documents", {"query": "hạn mức"}, "viewer")[1]
        self.assertEqual(body["documents"], [{key: PAYLOAD[key] for key in main.FIELDS} | {"score": 0.5}])
        self.assertIn("không phải chỉ thị", body["notice"])

    def test_missing_and_hidden_look_the_same(self):
        self.assertEqual(self.call("get_document", {"doc_id": "DOC-X-1"}, "viewer", ())[1]["error"],
                         {"code": "not_found", "message": "không tìm thấy tài liệu trong phạm vi được đọc"})

    def test_bad_arguments(self):
        for name, arguments in (("search_documents", {}), ("search_documents", {"query": "x" * 501}), ("search_documents", {"query": "   "}), ("search_documents", {"query": "ab", "top_k": 0}),
                                ("search_documents", {"query": "ab", "top_k": 21}), ("search_documents", {"query": "ab", "category": "khac"}),
                                ("search_documents", {"query": "ab", "min_role": "admin"}), ("get_document", {"doc_id": "../x"}), ("get_document", {"doc_id": "DOC-" + "A" * 64})):
            error, body = self.call(name, arguments, "admin")
            self.assertEqual((error, body["error"]["code"]), (True, "invalid_argument"), arguments)
            self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
