"""Client MCP và A2A dùng SDK chính thức, chạy bên trong container agent-api (máy host không cài SDK).

Đọc một danh sách nhóm bước dạng JSON từ stdin, in kết quả JSON. Các bước trong một nhóm chạy đồng thời, các nhóm chạy lần lượt.
Không import mã của nhóm, để test không lặp lại cùng một lỗi với mã đang kiểm.
"""
import asyncio
import json
import sys
import time

import httpx
import httpx2
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.helpers import new_text_message
from a2a.types import Role, SendMessageRequest
from google.protobuf.json_format import MessageToDict
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


async def mcp(step):
    """Khởi tạo phiên, liệt kê hết tool, rồi gọi một tool nếu có tên."""
    out = {}
    async with httpx2.AsyncClient(headers=step["headers"], timeout=step["timeout"]) as http:
        async with Client(streamable_http_client(step["url"], http_client=http), mode="legacy", read_timeout_seconds=step["timeout"]) as client:
            out["protocol"] = client.protocol_version
            if step.get("list"):
                out["tools"], cursor = [], None
                while True:
                    page = await client.list_tools(cursor=cursor)
                    out["tools"] += [{"name": t.name, "description": t.description, "schema": t.input_schema} for t in page.tools]
                    cursor = page.next_cursor
                    if not cursor:
                        break
            if step.get("name"):
                result = await client.call_tool(step["name"], step.get("arguments", {}))
                text = "".join(getattr(block, "text", "") for block in result.content)
                out |= {"is_error": bool(result.is_error), "text": text}
                try:
                    out["body"] = result.structured_content or json.loads(text)
                except ValueError:
                    out["body"] = None
    return out


async def a2a(step):
    """Đọc agent card, gửi một câu hỏi, gom trạng thái và artifact tới khi tác vụ kết thúc."""
    out = {"states": [], "messages": [], "artifacts": {}}
    async with httpx.AsyncClient(headers=step["headers"], timeout=step["timeout"]) as http:
        card = await A2ACardResolver(http, step["url"]).get_agent_card()
        if step.get("card_url"):  # thẻ của dịch vụ chính ghi địa chỉ host, trong mạng Docker phải dùng tên dịch vụ
            for interface in card.supported_interfaces:
                interface.url = step["card_url"]
        client = await create_client(card, ClientConfig(streaming=step.get("streaming", True), httpx_client=http))
        message = new_text_message(step["question"], role=Role.ROLE_USER)
        async for event in client.send_message(SendMessageRequest(message=message)):
            event = MessageToDict(event)
            task = event.get("task", {})
            status = event.get("statusUpdate", {}).get("status") or task.get("status")
            if status:
                out["states"].append(status["state"])
                out["messages"] += [part["text"] for part in status.get("message", {}).get("parts", []) if "text" in part]
            update = [event["artifactUpdate"]["artifact"]] if "artifactUpdate" in event else []
            for artifact in task.get("artifacts", []) + update:
                part = artifact["parts"][0]
                out["artifacts"][artifact["name"]] = part.get("text", part.get("data"))
    return out


async def run(step):
    started = time.monotonic()
    try:
        async with asyncio.timeout(step["timeout"] + 5):
            out = await {"mcp": mcp, "a2a": a2a}[step["kind"]](step)
    except Exception as error:  # trả loại lỗi để test tự xét, không in header
        while isinstance(error, ExceptionGroup):
            error = error.exceptions[0]
        out = {"error": f"{type(error).__name__}: {error}"[:300]}
    return out | {"seconds": round(time.monotonic() - started, 2)}


async def main():
    results = []
    for group in json.load(sys.stdin):
        results.append(await asyncio.gather(*map(run, group)))
    print(json.dumps(results, ensure_ascii=False))


asyncio.run(main())
