"""Đăng nhập, thứ tự kiểm quyền, header gửi tới gateway và các đường dẫn hội thoại. Gateway và mô hình được thay bằng bản giả."""
import contextlib
import unittest
from unittest.mock import AsyncMock, patch

from day28_common.tests.support import METRICS, SECRET, bad_tokens, claims

import httpx
import jwt
from fastapi.testclient import TestClient

from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from agent_api import gateway, main, tools
from day28_common import auth
from day28_common.mcp_client import ToolCallError

from .test_graph import ARGS, ASK, LISTED, Script, use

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
                else:  # hai công cụ nội bộ báo thiếu tham số, công cụ ghi đòi qua bước duyệt
                    self.assertEqual((response.status_code, self.sent.call_count), (409 if tool == "create_credit_request" else 422, 0), (tool, role))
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

    def test_local_tools(self):
        for tool, args in (("run_python", {"code": "print(1)"}), ("ask_research_agent", {"question": "Trần?"})):
            with patch.object(tools, tool, AsyncMock(return_value={"y": 2})) as local:
                self.assertEqual(self.call(tool, args=args).json(), {"tool": tool, "result": {"y": 2}})
                self.assertEqual(self.call(tool, "research", args=args).status_code, 403)
            local.assert_awaited_once()
            self.assertEqual(local.await_args.args[0], args)


class MemoryStore:
    """Giữ đúng giao diện của Store nhưng không cần Postgres."""

    def __init__(self):
        self.saver, self.busy = InMemorySaver(), set()

    @contextlib.asynccontextmanager
    async def exclusive(self, key):
        if key in self.busy:
            raise main.Busy
        self.busy.add(key)
        try:
            yield
        finally:
            self.busy.discard(key)


class Chat(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.sent = AsyncMock(return_value={"request_id": "R-1"})
        patches = [patch.object(gateway, "call", self.sent), patch.object(gateway, "tools", AsyncMock(return_value=LISTED))]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def script(self, *replies):
        main.app.state._state.update(store=self.store, llm=Script(replies=list(replies), seen=[]), agents={})

    def post(self, path, body, role="analyst", sub="an"):
        return client.post(path, json=body, headers={"Authorization": f"Bearer {auth.issue(sub, role, 60)}"})

    def get(self, thread, role="analyst", sub="an"):
        return client.get(f"/threads/{thread}", headers={"Authorization": f"Bearer {auth.issue(sub, role, 60)}"})

    def test_chat_and_thread(self):
        self.script(use("read_crm"), AIMessage("Hạn mức là 1"), AIMessage("Câu hai"))
        first = self.post("/chat", {"message": "Hạn mức của C-7301?"}).json()
        self.assertEqual(first, {"thread_id": first["thread_id"], "status": "done", "answer": "Hạn mức là 1", "tool_calls": ["read_crm"], "denied_tools": []})
        second = self.post("/chat", {"message": "Còn khách hàng đó?", "thread_id": first["thread_id"]}).json()
        self.assertEqual((second["tool_calls"], second["thread_id"]), ([], first["thread_id"]))
        saved = self.get(first["thread_id"]).json()
        self.assertEqual((set(saved), saved["messages"], saved["last"][-1]), ({"thread_id", "messages", "checkpoint_id", "last"}, 6, {"role": "assistant", "content": "Câu hai"}))
        for sub, role in (("binh", "analyst"), ("binh", "admin")):
            self.assertEqual(self.get(first["thread_id"], role, sub).status_code, 404)
            self.assertEqual(self.post("/chat/resume", {"thread_id": first["thread_id"], "approve": True}, role, sub).status_code, 404)
        self.assertEqual(self.get("khong-co").status_code, 404)

    def test_approval_round(self):
        self.script(use("create_credit_request", ARGS), AIMessage("Đã tạo R-1"))
        asked = self.post("/chat", {"message": ASK, "thread_id": "t1"}).json()
        self.assertEqual((asked["status"], set(asked["interrupt"]), asked["tool_calls"]), ("approval_required", {"action", "account_id", "requested_vnd", "reason", "message"}, ["create_credit_request"]))
        again = self.post("/chat", {"message": "Việc khác", "thread_id": "t1"}).json()
        self.assertEqual((again["status"], again["interrupt"]), ("approval_required", asked["interrupt"]))
        self.assertEqual(self.post("/chat/resume", {"thread_id": "t1", "approve": True}, "viewer").status_code, 403)
        self.assertEqual(self.post("/chat/resume", {"thread_id": "t1", "approve": True}, "viewer", "vu").status_code, 403)
        for body in ({"thread_id": "t1"}, {"thread_id": "t1", "approve": "true"}, {"thread_id": "t1", "approve": 1}, {"thread_id": "t1", "approve": True, "requested_vnd": 9}):
            self.assertEqual(self.post("/chat/resume", body).status_code, 422, body)
        self.sent.assert_not_called()
        done = self.post("/chat/resume", {"thread_id": "t1", "approve": True}).json()
        self.assertEqual((done["status"], done["answer"], "interrupt" in done), ("done", "Đã tạo R-1", False))
        self.assertEqual((self.post("/chat/resume", {"thread_id": "t1", "approve": True}).status_code, self.sent.await_count), (409, 1))

    def test_approved_write_continues_after_crash(self):
        """Tắt đúng lúc đã duyệt nhưng chưa ghi: lần duyệt lại chạy tiếp bằng khóa cũ."""
        self.script(use("create_credit_request", ARGS), AIMessage("Đã tạo R-1"))
        self.post("/chat", {"message": ASK, "thread_id": "t1"})
        self.sent.side_effect = [RuntimeError("tắt máy"), {"request_id": "R-1"}]
        with self.assertRaises(RuntimeError):
            self.post("/chat/resume", {"thread_id": "t1", "approve": True})
        self.assertEqual(self.post("/chat/resume", {"thread_id": "t1", "approve": True}).json()["answer"], "Đã tạo R-1")
        first, second = [call.args[1]["idempotency_key"] for call in self.sent.await_args_list]
        self.assertEqual(first, second)

    def test_busy_thread(self):
        self.script(AIMessage("x"))
        self.store.busy.add("an:t1")
        self.assertEqual(self.post("/chat", {"message": "Chào", "thread_id": "t1"}).status_code, 409)
        self.assertEqual(self.post("/chat", {"message": "Chào", "thread_id": "t1"}, sub="binh").status_code, 200)

    def test_bad_requests(self):
        self.script()
        for body in ({}, {"message": ""}, {"message": "  "}, {"message": "x" * 8001}, {"message": "x", "thread_id": "a:b"}, {"message": "x", "thread_id": ""}):
            self.assertEqual(self.post("/chat", body).status_code, 422, body)
        self.assertEqual(client.post("/chat", json={"message": "x"}).status_code, 401)
        self.assertEqual(self.post("/chat", {"message": "x"}, "research").status_code, 403)

    def test_errors_and_metrics(self):
        count = lambda name: main.CHATS.labels(name)._value.get()  # noqa: E731
        request = httpx.Request("POST", "http://litellm:4000")
        cases = ((main.openai.APIConnectionError(message="http://litellm:4000 sk-bi-mat", request=request), 502, "error"),
                 (main.openai.APITimeoutError(request=request), 504, "timeout"), (main.psycopg.OperationalError("host=postgres"), 503, "error"))
        for error, status, outcome in cases:
            self.script()
            before = count(outcome)
            with patch.object(Script, "_generate", side_effect=error):
                response = self.post("/chat", {"message": "Chào"})
            self.assertEqual((response.status_code, count(outcome)), (status, before + 1))
            self.assertFalse(any(word in response.text for word in ("litellm", "sk-bi-mat", "postgres")))
        self.script(AIMessage(""), AIMessage(""))
        self.assertEqual(self.post("/chat", {"message": "Chào"}).json()["answer"], main.NO_ANSWER)


if __name__ == "__main__":
    unittest.main()
