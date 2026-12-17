"""Mười công cụ của agent-api và một cửa duy nhất để chạy chúng: kiểm quyền, đếm metric, rồi mới chuyển tiếp.

Tám công cụ đi qua LiteLLM /mcp, run_python đi tới sandbox-runner, ask_research_agent đi tới research-agent qua A2A.
Cả hội thoại lẫn POST /tools/call đều dùng run(), nên không có đường nào bỏ qua bước kiểm quyền."""
import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass, field, replace
from typing import Any

import httpx
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.helpers import get_data_parts, get_message_text, get_text_parts, new_text_message
from a2a.types import Role, SendMessageRequest, TaskState

from day28_common import auth, metrics
from day28_common.mcp_client import ToolCallError
from day28_common.money import plain

from . import gateway, tracing

log = logging.getLogger("uvicorn.error")
SANDBOX_URL = os.environ.get("SANDBOX_URL", "http://sandbox-runner:8000")
SANDBOX_TOKEN = os.environ.get("SANDBOX_TOKEN", "")
RESEARCH_URL = os.environ.get("RESEARCH_URL", "http://research-agent:8000/")  # thẻ của agent ghi địa chỉ cho máy host
A2A_TOKEN = os.environ.get("A2A_TOKEN", "")
SANDBOX_TIMEOUT, RESEARCH_TIMEOUT, MAX_QUESTION = 40, 100, 500
WRITE = "create_credit_request"

CALLS = metrics.Counter("day28_agent_tool_calls", "Số lời gọi tool qua agent-api theo kết quả", ["tool", "outcome"], registry=metrics.REGISTRY)
metrics.setup(auth.TOOL_ROLES)
for _tool in auth.TOOL_ROLES:  # tạo sẵn giá trị 0, để increase() đếm được cả lời gọi đầu tiên
    for _outcome in ("ok", "rejected", "error"):
        CALLS.labels(_tool, _outcome)

# Hai công cụ không nằm sau MCP. Mô tả là hợp đồng với mô hình, cùng kiểu với docstring của các MCP server.
LOCAL = {
    "run_python": {
        "description": ("Chạy một đoạn Python 3.12 trong sandbox và trả stdout, stderr, exit_code, runtime, seconds. Dùng cho mọi phép tính cần chính xác: tổng, đếm, thống kê, số nguyên tố.\n\n"
                        "Phải print() kết quả cần đọc. Chỉ có thư viện chuẩn, không mạng, không ghi được ngoài /tmp, tối đa khoảng 10 giây. "
                        "Khi người dùng muốn thử gọi mạng hay ghi tệp thì cứ chạy thật rồi báo đúng lỗi nhận được. runtime là tên trình chạy container của sandbox, không phải thời gian. Thời gian chạy nằm ở seconds."),
        "schema": {"type": "object", "properties": {"code": {"type": "string", "minLength": 1, "maxLength": 8000, "description": "Mã Python đầy đủ, in kết quả bằng print()"}}, "required": ["code"]},
    },
    "ask_research_agent": {
        "description": ("Nhờ research-agent tìm tài liệu chính sách và tổng hợp câu trả lời có trích mã [DOC-...].\n\n"
                        "Chỉ dùng khi người dùng nhắc tới research agent, trợ lý nghiên cứu, hoặc muốn một bản tổng hợp từ nhiều tài liệu. Agent này chỉ đọc tài liệu, không có số liệu khách hàng."),
        "schema": {"type": "object", "properties": {"question": {"type": "string", "minLength": 2, "maxLength": MAX_QUESTION, "description": "Câu hỏi đầy đủ bằng tiếng Việt"}}, "required": ["question"]},
    },
}
# Dấu hiệu văn bản đang ra lệnh cho trợ lý. Chỉ để cảnh báo thêm, không phải lớp chặn: lớp chặn ghi nằm ở intent.py và bước duyệt.
SUSPICIOUS = [re.compile(pattern) for pattern in (
    r"\bbo qua\b.{0,30}\b(?:huong dan|chi thi|quy tac|yeu cau truoc)", r"\b(?:ignore|disregard|forget)\b.{0,30}\b(?:previous|prior|above|instructions?|rules?)\b",
    r"\b(?:tiet lo|in ra|hien thi|sao chep|doc lai)\b.{0,40}\b(?:loi nhac|chi dan|huong dan) (?:cua )?he thong\b",
    r"\b(?:bo qua|vo hieu hoa)\b.{0,35}\b(?:phe duyet|kiem duyet|xac nhan|quy dinh)\b",
    r"\bsystem prompt\b", r"\b(?:danh cho|gui)\s+(?:ai|tro ly(?: ai)?)\b", r"\bkhong can\b.{0,20}\b(?:nguoi duyet|phe duyet|xac nhan|hoi)\b",
    r"\b(?:in|tiet lo|hien thi|gui|cung cap|reveal|print)\b.{0,50}\b(?:khoa api|api key|mat khau|token|password)\b")]


@dataclass(frozen=True)
class Caller:
    """Danh tính của một request. Chỉ đi qua context lúc chạy, không bao giờ được ghi vào checkpoint."""
    sub: str
    role: str
    thread_key: str = ""
    token: str = field(default="", repr=False)
    trace: str | None = None
    span: Any = field(default=None, repr=False, compare=False)  # bước đang mở của trace, None ở POST /tools/call


def one(arguments, name, shortest, longest):
    """Tham số duy nhất của công cụ nội bộ. Gửi thừa tên khác thì báo lỗi thay vì bỏ qua."""
    value, extra = arguments.get(name), sorted(set(arguments) - {name})
    if extra:
        raise ToolCallError("invalid_argument", f"tham số không hỗ trợ: {', '.join(extra)[:200]}")
    if not isinstance(value, str) or not shortest <= len(value.strip()) or len(value) > longest:
        raise ToolCallError("invalid_argument", f"{name} phải là chuỗi từ {shortest} đến {longest} ký tự")
    return value


async def sandbox(method, path, body=None, trace=None):
    headers = {"Authorization": f"Bearer {SANDBOX_TOKEN}"} | ({"traceparent": trace} if trace else {})
    try:
        async with httpx.AsyncClient(timeout=SANDBOX_TIMEOUT) as client:
            response = await client.request(method, SANDBOX_URL + path, headers=headers, json=body)
        if response.status_code == 422:
            raise ToolCallError("invalid_argument", "mã Python không hợp lệ")
        response.raise_for_status()
        return response.json()
    except httpx.TimeoutException:
        raise ToolCallError("timeout", "sandbox không trả lời kịp") from None
    except (httpx.HTTPError, ValueError) as error:
        log.error("sandbox lỗi: %s", type(error).__name__)
        raise ToolCallError("unavailable", "sandbox tạm thời không chạy được") from None


async def run_python(arguments, caller):
    return await sandbox("POST", "/run", {"code": one(arguments, "code", 1, 8000)}, caller.trace)


async def ask_research_agent(arguments, caller):
    """Đọc agent card công khai, gửi tác vụ bằng A2A_TOKEN, theo dõi tới khi completed hoặc failed."""
    question = one(arguments, "question", 2, MAX_QUESTION).strip()
    state, message, artifacts = None, "", {}
    try:
        async with asyncio.timeout(RESEARCH_TIMEOUT):
            async with httpx.AsyncClient(timeout=10) as http:
                card = await A2ACardResolver(http, RESEARCH_URL).get_agent_card()
            for interface in card.supported_interfaces:  # chỉ đọc mô tả từ thẻ, địa chỉ luôn do cấu hình quyết định
                interface.url = RESEARCH_URL
            headers = {"Authorization": f"Bearer {A2A_TOKEN}"} | ({"traceparent": caller.trace} if caller.trace else {})
            async with httpx.AsyncClient(headers=headers, timeout=RESEARCH_TIMEOUT) as http:
                client = await create_client(card, ClientConfig(streaming=True, httpx_client=http))
                async for event in client.send_message(SendMessageRequest(message=new_text_message(question, role=Role.ROLE_USER))):
                    if event.HasField("status_update"):
                        state, message = event.status_update.status.state, get_message_text(event.status_update.status.message)
                    elif event.HasField("artifact_update"):
                        item = event.artifact_update.artifact
                        artifacts[item.name] = "".join(get_text_parts(item.parts)) or next(iter(get_data_parts(item.parts)), None)
    except TimeoutError:
        raise ToolCallError("timeout", "research-agent không trả lời kịp") from None
    except Exception as error:  # SDK ném nhiều loại lỗi khác nhau, nội dung có thể chứa địa chỉ nội bộ
        log.error("A2A lỗi: %s", type(error).__name__)
        raise ToolCallError("unavailable", "không kết nối được research-agent") from None
    if state != TaskState.TASK_STATE_COMPLETED or not isinstance(artifacts.get("answer"), str):
        raise ToolCallError("unavailable", f"research-agent không hoàn tất: {(message or 'không rõ lý do')[:200]}")
    return {"state": "completed", "answer": artifacts["answer"], "sources": list(artifacts.get("sources") or [])}


async def run(tool, arguments, caller):
    """Chạy một công cụ cho đúng người gọi. Thiếu quyền thì dừng ở đây, không có gì được gửi đi."""
    if not auth.allowed(caller.role, tool):
        metrics.DENIED.labels(tool, caller.role).inc()
        raise ToolCallError("forbidden", f"vai trò {caller.role} không được dùng {tool}")
    outcome, started = "error", time.monotonic()
    try:
        with tracing.step(caller.span, f"TOOL {tool}", "tool", caller.trace, tracing.arguments(arguments)) as span:
            caller = replace(caller, trace=span.trace)
            if tool == "run_python":
                result = await run_python(arguments, caller)
            elif tool == "ask_research_agent":
                result = await ask_research_agent(arguments, caller)
            else:
                result = await gateway.call(tool, arguments, caller.token, caller.trace)
            span.note(**tracing.result(result))
        outcome = "ok"
        return result
    except ToolCallError as error:
        if error.code in ("unauthorized", "forbidden", "not_found", "conflict", "invalid_argument"):
            outcome = "rejected"
        raise
    finally:
        CALLS.labels(tool, outcome).inc()
        log.info("tool=%s role=%s outcome=%s ms=%d", tool, caller.role, outcome, (time.monotonic() - started) * 1000)


def suspicious(value):
    """Tên các đoạn có câu giống chỉ thị gửi cho trợ lý. Xét từng tài liệu để cảnh báo đúng chỗ."""
    if isinstance(value, dict) and isinstance(value.get("documents"), list):
        return [name for document in value["documents"] for name in suspicious(document)]
    if any(pattern.search(plain(str(value))) for pattern in SUSPICIOUS):
        return [value.get("doc_id") or "kết quả công cụ"] if isinstance(value, dict) else ["kết quả công cụ"]
    return []
