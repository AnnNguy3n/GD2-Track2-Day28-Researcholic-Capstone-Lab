"""Gọi một tool qua MCP bằng SDK chính thức. Mỗi lời gọi mở một phiên riêng với header của đúng người dùng đó."""
import asyncio
import json
import logging
import re
import secrets

import httpx2
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client

log = logging.getLogger("uvicorn.error")
CODES = {"unauthorized", "forbidden", "unknown_tool", "invalid_argument", "not_found", "conflict", "unavailable", "internal"}


class ToolCallError(Exception):
    """Tool báo lỗi hoặc không gọi được. code là một trong CODES, thêm gateway và timeout."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def traceparent(value=None):
    """Giữ traceparent hợp lệ của người gọi để nối vết, nếu không có thì sinh mới."""
    return value if value and re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}", value) else f"00-{secrets.token_hex(16)}-{secrets.token_hex(8)}-01"


def read(result):
    """MCP báo lỗi của tool bằng is_error bên trong HTTP 200, nên phải xét cờ này thay vì mã HTTP."""
    text = "".join(getattr(block, "text", "") for block in result.content)
    body = result.structured_content
    if body is None:
        try:
            body = json.loads(text)
        except ValueError:
            body = None
    if not result.is_error:
        if not isinstance(body, dict):
            raise ToolCallError("gateway", "công cụ trả kết quả không đúng định dạng")
        return body
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict) and error.get("code") in CODES:
        raise ToolCallError(error["code"], str(error.get("message")))
    # Lỗi do chính gateway sinh ra có thể chứa địa chỉ nội bộ, chỉ ghi loại lỗi rồi trả câu chung.
    log.error("gateway báo lỗi không có cấu trúc")
    raise ToolCallError("gateway", "không gọi được công cụ qua gateway")


async def session(url, headers, timeout, name, steps):
    """Mở một phiên, chạy steps(client) rồi đóng. name chỉ dùng để ghi log."""
    try:
        async with asyncio.timeout(timeout):
            async with httpx2.AsyncClient(headers=headers, timeout=timeout) as http:
                async with Client(streamable_http_client(url, http_client=http), mode="legacy", read_timeout_seconds=timeout) as client:
                    return await steps(client)
    except TimeoutError:
        raise ToolCallError("timeout", "công cụ không trả lời kịp") from None
    except (MCPError, httpx2.HTTPError, OSError, ExceptionGroup) as error:
        log.error("không gọi được %s: %s", name, type(error).__name__)
        raise ToolCallError("gateway", "không kết nối được tới máy chủ công cụ") from None


async def call_tool(url, headers, name, arguments, timeout):
    return read(await session(url, headers, timeout, name, lambda client: client.call_tool(name, arguments)))


async def list_tools(url, headers, timeout):
    """{tên tool: (mô tả, JSON schema của tham số)}."""
    async def steps(client):
        found, cursor = {}, None
        while True:
            page = await client.list_tools(cursor=cursor)
            found.update({tool.name: (tool.description or "", tool.input_schema) for tool in page.tools})
            if not (cursor := page.next_cursor):
                return found
    return await session(url, headers, timeout, "tools/list", steps)
