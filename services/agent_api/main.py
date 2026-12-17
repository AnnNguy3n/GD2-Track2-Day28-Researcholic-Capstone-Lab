"""agent-api: đăng nhập, hội thoại có bộ nhớ, duyệt người, gọi công cụ và metrics theo docs/API-SPEC.md."""
import asyncio
import logging
import os
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import openai
import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.errors import GraphRecursionError
from langgraph.types import Command
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from day28_common import auth, metrics
from day28_common.mcp_client import ToolCallError, traceparent as valid_trace

from . import gateway, graph, tools, tracing
from .prompt import safe
from .store import Busy, Store
from .tools import WRITE, Caller

log = logging.getLogger("uvicorn.error")
TOKEN_TTL = 3600
USERS = {"analyst": os.environ.get("ANALYST_PASSWORD", ""), "viewer": os.environ.get("VIEWER_PASSWORD", "")}
METRICS_TOKEN = os.environ.get("METRICS_TOKEN", "")
auth.require_secret()
if not all(USERS.values()):
    raise SystemExit("thiếu ANALYST_PASSWORD hoặc VIEWER_PASSWORD")

CHATTERS = {"viewer", "analyst", "admin"}  # research là danh tính của research-agent, không phải người dùng
CHAT_TIMEOUT = 180
OUTCOMES = ("done", "approval_required", "error", "timeout")
CHATS = metrics.Counter("day28_agent_chats", "Số lượt chat và lượt duyệt theo kết quả", ["outcome"], registry=metrics.REGISTRY)
SECONDS = metrics.Histogram("day28_agent_chat_seconds", "Thời gian xử lý một lượt chat hoặc lượt duyệt", registry=metrics.REGISTRY,
                            buckets=(0.5, 1, 2, 3, 5, 8, 12, 20, 30, 45, 60, 90, 120, 180))
for name in OUTCOMES:
    CHATS.labels(name)
# Mã lỗi của tool -> mã HTTP. 404 của tool lạ và 404 của dữ liệu không tồn tại phân biệt bằng detail.code.
STATUS = {"unauthorized": 401, "forbidden": 403, "not_found": 404, "unknown_tool": 502, "conflict": 409, "invalid_argument": 422,
          "unavailable": 503, "timeout": 504, "gateway": 502, "internal": 502}

NO_ANSWER = "Tôi chưa tổng hợp được câu trả lời cho câu hỏi này. Bạn thử hỏi lại ngắn hơn hoặc tách thành từng ý."


@asynccontextmanager
async def lifespan(app):
    tracing.start()
    try:
        async with Store().opened() as store:
            app.state.store, app.state.llm, app.state.agents = store, graph.model(), {}
            yield
    finally:
        await asyncio.to_thread(tracing.stop)


app = FastAPI(title="day28-agent-api", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


def fail(status, code, message):
    return HTTPException(status, {"code": code, "message": message}, {"WWW-Authenticate": "Bearer"} if status == 401 else None)


def user(authorization: str | None = Header(None)):
    """Trả (claims, token). Vai trò chỉ lấy từ chữ ký của JWT, không đọc từ body hay header khác."""
    try:
        token = auth.bearer(authorization)
        return auth.verify(token), token
    except auth.Unauthorized as error:
        metrics.AUTH_FAILURES.labels(error.reason).inc()
        raise fail(401, "unauthorized", str(error)) from None
    except auth.Forbidden as error:
        metrics.AUTH_FAILURES.labels("role").inc()
        raise fail(403, "forbidden", str(error)) from None


class Login(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


class ToolCall(BaseModel):
    tool: str = Field(min_length=1, max_length=64)
    args: dict[str, Any] = Field(default_factory=dict)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/auth/login")
def login(body: Login):
    expected = USERS.get(body.username, secrets.token_hex(24))  # tên lạ vẫn so sánh, để thời gian trả lời như nhau
    if not secrets.compare_digest(body.password.encode(), expected.encode()) or body.username not in USERS:
        raise fail(401, "unauthorized", "sai tên đăng nhập hoặc mật khẩu")
    return {"access_token": auth.issue(body.username, body.username, TOKEN_TTL), "token_type": "bearer", "role": body.username}


def person(caller=Depends(user), traceparent: str | None = Header(None)):
    """Người dùng của hội thoại. Trả Caller chưa gắn hội thoại nào."""
    claims, token = caller
    if claims["role"] not in CHATTERS:
        raise fail(403, "forbidden", f"vai trò {claims['role']} không dùng được hội thoại")
    return Caller(claims["sub"], claims["role"], token=token, trace=valid_trace(traceparent))


THREAD = r"^[A-Za-z0-9._-]{1,100}$"  # không có dấu hai chấm, nên <sub>:<thread_id> luôn tách được duy nhất


class Chat(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    thread_id: str | None = Field(None, pattern=THREAD)

    @field_validator("message")
    @classmethod
    def readable(cls, value):
        value = value.replace("\x00", "").strip()  # Postgres không lưu được ký tự NUL
        if not value:
            raise ValueError("message không được để trống")
        return value


class Resume(BaseModel):
    model_config = ConfigDict(extra="forbid")  # người duyệt chỉ đồng ý hoặc từ chối, không sửa được nội dung
    thread_id: str = Field(pattern=THREAD)
    approve: StrictBool


def bind(caller, thread_id):
    return Caller(caller.sub, caller.role, f"{caller.sub}:{thread_id}", caller.token, caller.trace)


async def agent_for(caller):
    """Đồ thị không chứa danh tính nên dùng chung cho mọi người, chỉ dựng lại khi mô tả công cụ đổi."""
    listed = await gateway.tools(caller.token, caller.trace)
    cached = app.state.agents
    if cached.get("listed") is not listed:
        cached.update(listed=listed, agent=graph.build(app.state.llm, listed, app.state.store.saver))
    return cached["agent"]


def pending(snapshot):
    """Nội dung đang chờ duyệt của hội thoại, None nếu không có."""
    return next((item.value for item in snapshot.interrupts), None)


def present(thread_id, snapshot):
    messages, waiting = snapshot.values.get("messages", []), pending(snapshot)
    body = {"thread_id": thread_id, "status": "approval_required" if waiting else "done",
            "tool_calls": [call["name"] for call in graph.called(messages)], "denied_tools": graph.denied(messages)}
    if waiting:
        return body | {"answer": waiting["message"], "interrupt": waiting}
    last = messages[-1] if messages and isinstance(messages[-1], AIMessage) else None
    return body | {"answer": safe(last.text.strip()) if last and last.text.strip() else NO_ANSWER}


async def turn(caller, thread_id, step, kind):
    """Chạy một lượt trong khi giữ khóa của hội thoại. step(agent, config, snapshot) trả đầu vào của đồ thị, hoặc câu trả lời có sẵn."""
    caller, started, outcome = bind(caller, thread_id), time.monotonic(), "error"
    span = None
    try:
        async with asyncio.timeout(CHAT_TIMEOUT), app.state.store.exclusive(caller.thread_key):
            agent, config = await agent_for(caller), graph.config(caller.thread_key)
            given = step(await agent.aget_state(config))
            if isinstance(given, dict) and "status" in given:
                outcome = given["status"]
                return given
            span = tracing.turn(caller, kind=kind)
            caller = replace(caller, span=span, trace=span.trace)
            # sync: mỗi bước ghi xong checkpoint rồi mới chạy bước sau, nên khóa luôn nằm trong Postgres trước lúc hỏi duyệt và lúc ghi.
            await agent.ainvoke(given, config, context=caller, durability="sync")
            body = present(thread_id, await agent.aget_state(config))
            outcome = body["status"]
            span.note(tool_calls=body["tool_calls"], denied_tools=body["denied_tools"], answer_chars=len(body["answer"]))
            return body
    except HTTPException:
        outcome = None  # yêu cầu không hợp lệ, không phải một lượt chat hỏng
        raise
    except Busy:
        outcome = None
        raise fail(409, "busy", "hội thoại này đang xử lý một yêu cầu khác, thử lại sau") from None
    except (TimeoutError, openai.APITimeoutError):
        outcome = "timeout"
        raise fail(504, "timeout", "quá thời gian xử lý, thử lại sau") from None
    except ToolCallError as error:  # không đọc được danh sách công cụ
        raise fail(STATUS[error.code], error.code, str(error)) from None
    except openai.OpenAIError as error:  # thông điệp gốc có thể chứa khóa và địa chỉ nội bộ
        log.error("gọi llm lỗi: %s", type(error).__name__)
        raise fail(502, "llm", "không gọi được mô hình ngôn ngữ, thử lại sau") from None
    except (psycopg.Error, PoolTimeout) as error:
        log.error("bộ nhớ hội thoại lỗi: %s", type(error).__name__)
        raise fail(503, "unavailable", "bộ nhớ hội thoại tạm thời không dùng được") from None
    except GraphRecursionError:
        raise fail(502, "llm", "lượt này cần quá nhiều bước, hãy tách nhỏ câu hỏi") from None
    finally:
        elapsed = time.monotonic() - started
        if outcome:
            CHATS.labels(outcome).inc()
            SECONDS.observe(elapsed)
            span = span or tracing.turn(caller, kind=kind)  # hỏng trước khi đồ thị chạy thì vẫn có trace
            span.note(status=outcome, ms=round(elapsed * 1000))
            span.end(outcome if outcome in ("error", "timeout") else None)
        log.info("chat role=%s outcome=%s ms=%d trace=%s", caller.role, outcome or "rejected", elapsed * 1000, caller.trace.split("-")[1])


@app.post("/chat")
async def chat(body: Chat, caller=Depends(person)):
    thread_id = body.thread_id or uuid.uuid4().hex

    def step(snapshot):
        if pending(snapshot):  # trả lời yêu cầu đang chờ trước, không để tin nhắn mới âm thầm hủy nó
            waiting = present(thread_id, snapshot)
            return waiting | {"answer": f"Hội thoại này còn một yêu cầu chờ duyệt nên tin nhắn mới chưa được xử lý. {waiting['answer']}"}
        return graph.new_turn(body.message)

    return await turn(caller, thread_id, step, "chat")


@app.post("/chat/resume")
async def resume(body: Resume, caller=Depends(person)):
    if not auth.allowed(caller.role, WRITE):
        metrics.DENIED.labels(WRITE, caller.role).inc()
        raise fail(403, "forbidden", f"vai trò {caller.role} không được duyệt yêu cầu")

    def step(snapshot):
        if not snapshot.values.get("messages"):
            raise fail(404, "not_found", "không có hội thoại này")
        if pending(snapshot):
            return Command(resume={"approved": body.approve})
        # Đã duyệt nhưng agent-api bị tắt trước khi ghi xong: chạy tiếp đúng bước dở với khóa đã lưu.
        if body.approve and (snapshot.values.get("write") or {}).get("status") == "approved" and snapshot.next:
            return None
        raise fail(409, "no_pending", "hội thoại này không có yêu cầu nào đang chờ duyệt")

    return await turn(caller, body.thread_id, step, "resume")


@app.get("/threads/{thread_id}")
async def thread(thread_id: str, caller=Depends(person)):
    """Chỉ tìm trong phần của người gọi. Hội thoại của người khác và hội thoại không tồn tại trả cùng một lỗi 404."""
    try:
        saved = await app.state.store.saver.aget_tuple(graph.config(bind(caller, thread_id).thread_key))
    except (psycopg.Error, PoolTimeout) as error:
        log.error("bộ nhớ hội thoại lỗi: %s", type(error).__name__)
        raise fail(503, "unavailable", "bộ nhớ hội thoại tạm thời không dùng được") from None
    messages = saved.checkpoint["channel_values"].get("messages", []) if saved else []
    if not messages:
        raise fail(404, "not_found", "không có hội thoại này")
    said = [{"role": "user" if isinstance(m, HumanMessage) else "assistant", "content": safe(m.text)[:500]}
            for m in messages if isinstance(m, (HumanMessage, AIMessage)) and m.text.strip()]
    return {"thread_id": thread_id, "messages": len(messages), "checkpoint_id": saved.checkpoint["id"], "last": said[-4:]}


@app.get("/sandbox/probe")
async def sandbox_probe(caller=Depends(user), traceparent: str | None = Header(None)):
    """Kernel và runtime đo từ một container tạm thật."""
    try:
        return await tools.sandbox("GET", "/probe", trace=traceparent)
    except ToolCallError as error:
        raise fail(STATUS[error.code], error.code, str(error)) from None


@app.post("/tools/call")
async def call_tool(body: ToolCall, caller=Depends(user), traceparent: str | None = Header(None)):
    claims, token = caller
    if body.tool not in auth.TOOL_ROLES:
        raise fail(404, "unknown_tool", "không có công cụ này")
    if body.tool == WRITE and auth.allowed(claims["role"], WRITE):
        # Đường này không có bước người duyệt. Muốn ghi thì phải qua /chat rồi /chat/resume.
        raise fail(409, "approval_required", "tạo yêu cầu hạn mức phải qua bước xác nhận của người duyệt")
    try:
        return {"tool": body.tool, "result": await tools.run(body.tool, body.args, Caller(claims["sub"], claims["role"], token=token, trace=traceparent))}
    except ToolCallError as error:
        raise fail(STATUS[error.code], error.code, str(error)) from None


@app.get("/metrics")
def prometheus(authorization: str | None = Header(None)):
    """Nhận METRICS_TOKEN (dành cho Prometheus) hoặc JWT hợp lệ bất kỳ."""
    if not (METRICS_TOKEN and secrets.compare_digest((authorization or "").encode(), f"Bearer {METRICS_TOKEN}".encode())):
        user(authorization)
    return Response(metrics.render(), headers={"Content-Type": metrics.CONTENT_TYPE})
