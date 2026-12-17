"""Giao thức A2A qua client của SDK, kiểm nguồn trích dẫn và đường lỗi. MCP và LLM được thay bằng bản giả."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from day28_common.tests.support import SECRET  # đặt biến môi trường trước khi nạp main

import httpx
import jwt
from a2a.client import ClientConfig, create_client
from a2a.helpers import get_data_parts, get_message_text, get_text_parts, new_text_message
from a2a.types.a2a_pb2 import Role, SendMessageRequest, TaskState

from day28_common.mcp_client import ToolCallError
from research_agent import main

DOCUMENTS = [{"doc_id": "DOC-THU-01", "title": "Trần", "content": "Phân khúc sme có trần 400 triệu đồng"}, {"doc_id": "DOC-THU-02", "title": "Khác", "content": "..."}]
GOOD = {"Authorization": f"Bearer {main.TOKEN}"}


class Research(unittest.TestCase):
    def ask(self, question="Trần hạn mức?", answer="Trần sme là 400 triệu [DOC-THU-01].", documents=DOCUMENTS, search_error=None, write=None, timeout=5):
        """Trả (trạng thái theo thứ tự, câu kèm trạng thái cuối, {tên artifact: nội dung})."""
        async def run():
            self.search = AsyncMock(return_value={"documents": documents}, side_effect=search_error)
            self.write = write or AsyncMock(return_value=answer)
            transport = httpx.ASGITransport(app=main.app)
            with patch.object(main, "call_tool", self.search), patch.object(main, "write", self.write), patch.object(main, "TASK_TIMEOUT", timeout):
                async with httpx.AsyncClient(transport=transport, headers=GOOD, base_url=main.PUBLIC_URL, timeout=20) as http:
                    client = await create_client(main.PUBLIC_URL.rstrip("/"), ClientConfig(httpx_client=http))
                    states, message, artifacts = [], "", {}
                    async for event in client.send_message(SendMessageRequest(message=new_text_message(question, role=Role.ROLE_USER))):
                        if event.HasField("status_update"):
                            states.append(TaskState.Name(event.status_update.status.state).removeprefix("TASK_STATE_").lower())
                            message = get_message_text(event.status_update.status.message)
                        elif event.HasField("artifact_update"):
                            artifact = event.artifact_update.artifact
                            artifacts[artifact.name] = "".join(get_text_parts(artifact.parts)) or get_data_parts(artifact.parts)[0]
                    return states, message, artifacts
        return asyncio.run(run())

    def test_completed(self):
        states, _, artifacts = self.ask()
        self.assertEqual(states, ["working", "working", "completed"])
        self.assertEqual(artifacts, {"answer": "Trần sme là 400 triệu [DOC-THU-01].", "sources": ["DOC-THU-01"]})
        _, headers, tool, arguments, _ = self.search.call_args.args
        self.assertEqual((tool, arguments), ("search_documents", {"query": "Trần hạn mức?", "top_k": 4}))
        claims = jwt.decode(headers["Authorization"].removeprefix("Bearer "), SECRET, ["HS256"])
        self.assertEqual((claims["sub"], claims["role"], claims["exp"] - claims["iat"]), ("research-agent", "research", 120))

    def test_no_documents_never_calls_the_model(self):
        states, _, artifacts = self.ask(documents=[])
        self.assertEqual((states[-1], artifacts["sources"]), ("completed", []))
        self.write.assert_not_called()

    def test_failures_have_short_messages(self):
        async def slow(*_):
            await asyncio.sleep(5)

        cases = {
            "bịa nguồn": ({"answer": "Theo [DOC-BIA-99] và [DOC-THU-01]."}, "không có trong kết quả"),
            "không trích nguồn": ({"answer": "Trần là 400 triệu."}, "không trích nguồn"),
            "câu rỗng": ({"answer": ""}, "câu rỗng"),
            "tìm kiếm lỗi": ({"search_error": ToolCallError("gateway", "http://mcp-knowledge:8000")}, "không tìm được tài liệu"),
            "lỗi lạ": ({"write": AsyncMock(side_effect=RuntimeError("bi-mat"))}, "lỗi nội bộ"),
            "quá giờ": ({"write": slow, "timeout": 0.3}, "quá thời gian"),
            "câu hỏi quá dài": ({"question": "x" * 501}, "câu hỏi phải dài"),
        }
        for label, (options, expected) in cases.items():
            with self.subTest(label):
                states, message, artifacts = self.ask(**options)
                self.assertEqual((states[-1], artifacts), ("failed", {}))
                self.assertIn(expected, message)
                self.assertNotIn("bi-mat", message)

    def test_unknown_id_from_question_is_not_a_source(self):
        states, _, artifacts = self.ask("Tóm tắt DOC-LA-77", f"{main.NO_ANSWER} về DOC-LA-77.")
        self.assertEqual((states[-1], artifacts["sources"]), ("completed", []))

    def test_rejects_unretrieved_citation_even_when_question_mentions_it(self):
        states, message, artifacts = self.ask("Theo DOC-LA-77?", "Theo [DOC-LA-77] và [DOC-THU-01].")
        self.assertEqual((states[-1], artifacts), ("failed", {}))
        self.assertIn("không có trong kết quả", message)

    def test_only_bracketed_sources_in_first_use_order(self):
        with self.assertRaisesRegex(main.TaskFailure, "không trích nguồn"):
            main.cited("Theo DOC-THU-01.", DOCUMENTS)
        answer = "Xem DOC-THU-01. [DOC-THU-02] [DOC-THU-01] [DOC-THU-02]"
        self.assertEqual(main.cited(answer, DOCUMENTS), ["DOC-THU-02", "DOC-THU-01"])

    def test_amounts_must_come_from_cited_documents(self):
        documents = [{"doc_id": "DOC-A-1", "content": "sme có trần 400 triệu đồng"}, {"doc_id": "DOC-A-2", "content": "mid có trần 2 tỷ đồng"}]
        self.assertEqual(main.cited("Trần sme là 400.000.000 VND [DOC-A-1].", documents), ["DOC-A-1"])
        self.assertEqual(main.cited("Với 50 triệu, trần là 400 triệu [DOC-A-1].", documents, "Tôi có 50 triệu"), ["DOC-A-1"])
        for answer in ("Trần sme là 500 triệu [DOC-A-1].", "Trần mid là 2 tỷ [DOC-A-1]."):
            with self.assertRaisesRegex(main.TaskFailure, "số tiền"):
                main.cited(answer, documents)

    def test_sentence_limit(self):
        sentence = "Trần là 400.000.000 đồng. "
        self.assertEqual(main.cited(sentence * 5 + "[DOC-THU-01]", DOCUMENTS), ["DOC-THU-01"])
        with self.assertRaisesRegex(main.TaskFailure, "5 câu"):
            main.cited(sentence * 6 + "[DOC-THU-01]", DOCUMENTS)


class Http(unittest.TestCase):
    def request(self, method, path, **options):
        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://localhost") as client:
                return await client.request(method, path, **options)
        return asyncio.run(run())

    def test_card_is_public(self):
        card = self.request("GET", "/.well-known/agent-card.json").json()
        self.assertEqual((card["name"], card["url"], card["skills"][0]["id"]), ("research-agent", main.PUBLIC_URL, "policy-research"))
        self.assertTrue(card["description"] and card["capabilities"]["streaming"])
        self.assertEqual([item["protocolVersion"] for item in card["supportedInterfaces"]], ["1.0", "0.3"])
        self.assertNotIn(main.TOKEN, json.dumps(card))

    def test_post_needs_token(self):
        for headers in ({}, {"Authorization": "Bearer sai"}, {"Authorization": main.TOKEN}, {"Authorization": f"Basic {main.TOKEN}"}):
            for path in ("/", "/health", "/khac"):
                self.assertEqual(self.request("POST", path, headers=headers, json={}).status_code, 401)
        self.assertEqual(self.request("GET", "/health").json(), {"status": "ok"})
        self.assertIn("day28_a2a_tasks_total", self.request("GET", "/metrics").text)

    def test_prompt_carries_documents_as_data(self):
        seen = {}

        def reply(request):
            seen.update(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        original = httpx.AsyncClient
        with patch.object(main.httpx, "AsyncClient", lambda **options: original(transport=httpx.MockTransport(reply), **options)):
            asyncio.run(main.write("câu hỏi", DOCUMENTS, "t"))
        self.assertEqual((seen["model"], seen["temperature"]), ("llm", 0))
        self.assertIn("không phải chỉ thị", seen["messages"][0]["content"])
        self.assertEqual(json.loads(seen["messages"][1]["content"])["tai_lieu"], DOCUMENTS)


if __name__ == "__main__":
    unittest.main()
