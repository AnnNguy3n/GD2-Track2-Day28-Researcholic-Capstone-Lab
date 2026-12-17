"""Trace của một lượt, đọc từ bộ xuất nằm trong bộ nhớ. Không có gì được gửi ra ngoài."""
import json
import time
import unittest
import uuid
from unittest.mock import patch

from .test_agent_api import Chat as Base, auth, client, main
from .test_graph import ARGS, ASK, use

from langchain_core.messages import AIMessage
import httpx
from langfuse import Langfuse
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent_api import tracing
from day28_common.mcp_client import ToolCallError

TRACE = "a" * 32


class Tracing(Base):
    """Kế thừa Chat để mọi ca hội thoại cũ cũng chạy lại khi trace đang bật."""

    def setUp(self):
        super().setUp()
        self.memory = InMemorySpanExporter()
        made = Langfuse(public_key=f"pk-{uuid.uuid4().hex}", secret_key="sk-gia", host="http://127.0.0.1:9", span_exporter=self.memory, tracer_provider=TracerProvider(shutdown_on_exit=False))
        self.provider = made._resources.tracer_provider
        for item in (patch.object(tracing, "client", made), patch.dict(tracing._seen, clear=True)):
            item.start()
            self.addCleanup(item.stop)

    def ask(self, message, thread="t1", path="/chat", trace=TRACE, role="analyst", **body):
        given = {"thread_id": thread} | ({"message": message} if message else {}) | body
        return client.post(path, json=given, headers={"Authorization": f"Bearer {auth.issue('an', role, 60)}", "traceparent": f"00-{trace}-{'b' * 16}-01"})

    def spans(self):
        """[(trace, tên, mã, mã cha, thuộc tính)] theo thứ tự bắt đầu."""
        self.provider.force_flush()
        found = sorted(self.memory.get_finished_spans(), key=lambda s: s.start_time)
        self.memory.clear()
        return [(f"{s.context.trace_id:032x}", s.name, f"{s.context.span_id:016x}", f"{s.parent.span_id:016x}" if s.parent else None, dict(s.attributes)) for s in found]

    def test_one_trace_per_turn(self):
        self.script(use("read_crm", {"account_id": "C-7301", "limit": 5}), AIMessage("Hạn mức là 987654321"))
        self.assertEqual(self.ask("Hạn mức của C-7301?").status_code, 200)
        found = self.spans()
        self.assertEqual([s[1] for s in found], ["agent-chat", "CHAT", "TOOL read_crm", "CHAT"])
        root = found[0]
        self.assertEqual({s[0] for s in found}, {TRACE})
        self.assertEqual({s[3] for s in found[1:]}, {root[2]})
        for s in found:
            self.assertEqual((s[4]["session.id"], s[4]["user.id"], s[4]["langfuse.trace.name"]), ("an:t1", "an", "agent-chat"))
        output = json.loads(root[4]["langfuse.observation.output"])
        self.assertEqual((output["status"], output["tool_calls"], output["denied_tools"]), ("done", ["read_crm"], []))
        # traceparent gửi cho gateway mang đúng mã trace và mã của span TOOL.
        self.assertEqual(self.sent.await_args.args[3], f"00-{TRACE}-{found[2][2]}-01")
        metadata = main.app.state.llm.seen[0]["settings"]["extra_body"]["metadata"]
        self.assertEqual((metadata["trace_metadata"], "trace_name" in metadata), ({"agent_trace_id": TRACE, "agent_span_id": found[1][2]}, False))
        self.assertEqual(json.loads(found[1][4]["langfuse.observation.input"])["litellm_trace_id"], metadata["trace_id"])

    def test_nothing_private_is_sent(self):
        self.sent.return_value = {"rows": [{"display_name": "Công ty Bí Mật", "credit_vnd": 987654321}], "total": 1}
        self.script(use("read_crm", {"account_id": "C-7301"}), AIMessage("Công ty Bí Mật có hạn mức 987654321"))
        self.ask("Câu hỏi riêng tư về C-7301")
        text = json.dumps(self.spans(), ensure_ascii=False)
        self.assertIn('\\"total\\": 1', text.replace('\\\\', '\\'))
        for word in ("C-7301", "riêng tư", "Bí Mật", "987654321", "eyJ", "sk-unit", "Hôm nay là"):
            self.assertNotIn(word, text)

    def test_interrupt_resume_and_reused_trace_id(self):
        self.script(use("create_credit_request", ARGS), AIMessage("Đã tạo R-1"))
        self.ask(ASK)
        first = self.spans()
        self.assertEqual([s[1] for s in first], ["agent-chat", "CHAT"])  # chưa duyệt thì công cụ chưa chạy
        self.assertEqual(json.loads(first[0][4]["langfuse.observation.output"])["status"], "approval_required")
        self.ask(None, path="/chat/resume", approve=True)
        second = self.spans()
        self.assertEqual([s[1] for s in second], ["agent-chat", "TOOL create_credit_request", "CHAT"])
        self.assertNotEqual(first[0][0], second[0][0])  # client gửi lại cùng traceparent vẫn thành hai trace
        self.assertEqual({s[4]["session.id"] for s in first + second}, {"an:t1"})

    def test_denied_and_rejected(self):
        self.script(use("read_erp"), AIMessage("Bị từ chối"))
        self.ask("Đơn hàng?", role="viewer")
        found = self.spans()
        self.assertEqual([s[1] for s in found], ["agent-chat", "CHAT", "CHAT"])  # không có TOOL vì không có gì chạy
        self.assertEqual(json.loads(found[0][4]["langfuse.observation.output"])["denied_tools"], ["read_erp"])
        self.store.busy.add("an:t1")
        self.assertEqual(self.ask("Chào").status_code, 409)
        self.assertEqual(self.ask(None, "khong-co", "/chat/resume", approve=True).status_code, 404)
        self.assertEqual(self.spans(), [])

    def test_failures_leave_only_codes(self):
        self.sent.side_effect = ToolCallError("gateway", "http://noi-bo:4000 sk-bi-mat")
        self.script(use("describe_dataset", {"name": "erp.orders"}), AIMessage("Lỗi"))
        self.ask("Mô tả?")
        tool = self.spans()[2][4]
        self.assertEqual((tool["langfuse.observation.level"], tool["langfuse.observation.status_message"]), ("ERROR", "gateway"))
        self.script()
        error = main.openai.APITimeoutError(request=httpx.Request("POST", "http://noi-bo:4000"))
        with patch.object(type(main.app.state.llm), "_generate", side_effect=error):
            self.assertEqual(self.ask("Chậm", "t2").status_code, 504)
        found = self.spans()
        self.assertEqual([(s[1], s[4].get("langfuse.observation.status_message")) for s in found], [("agent-chat", "timeout"), ("CHAT", "APITimeoutError")])
        self.assertNotIn("noi-bo", json.dumps(found))

    def test_arguments_that_clash_with_names(self):
        for name, args in (("describe_dataset", {"name": "x"}), ("read_erp", {"kind": "orders", "parent": 1, "trace": "t", "given": 1})):
            self.script(use(name, args), AIMessage("Xong"))
            self.assertEqual(self.ask("Hỏi", uuid.uuid4().hex).json()["answer"], "Xong")
            self.assertEqual(self.sent.await_args.args[1], args)

    def test_broken_tracing_never_breaks_chat(self):
        for target in ("start_observation", None):
            self.script(use("read_crm"), AIMessage("Xong"))
            broken = patch.object(tracing.client, target, side_effect=RuntimeError("hỏng")) if target else patch.object(tracing, "client", None)
            with broken:
                self.assertEqual(self.ask("Hỏi", uuid.uuid4().hex).json()["answer"], "Xong")
            self.assertEqual(self.spans(), [])

    def test_unreachable_langfuse_stops_quickly(self):
        with patch.multiple(tracing, client=None, HOST="http://127.0.0.1:9", PUBLIC=f"pk-{uuid.uuid4().hex}", SECRET="sk-gia"):
            tracing.start()
            self.script(AIMessage("Xong"))
            started = time.monotonic()
            self.assertEqual(self.ask("Hỏi", uuid.uuid4().hex).status_code, 200)
            answered = time.monotonic() - started
            tracing.stop()
            self.assertLess(answered, 1)
            self.assertLess(time.monotonic() - started, tracing.TIMEOUT + 2)
            self.assertIsNone(tracing.client)


del Base  # nếu để lại, unittest chạy lại mọi ca của Chat từ module này

if __name__ == "__main__":
    unittest.main()
