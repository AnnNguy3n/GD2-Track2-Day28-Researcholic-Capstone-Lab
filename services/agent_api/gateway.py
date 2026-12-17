"""Đường duy nhất từ agent-api tới MCP: endpoint /mcp của LiteLLM. Gateway lỗi thì báo lỗi, không gọi thẳng MCP server."""
import os
import time

from day28_common import mcp_client

URL = os.environ.get("LITELLM_URL", "http://litellm:4000") + "/mcp"
TIMEOUT = 30
LIST_TTL = 300  # mô tả tool chỉ đổi khi dựng lại MCP server
# Tên ngắn -> tên server khai báo trong config/litellm/config.yaml. Người gọi chỉ chọn được tên ngắn có trong bảng này.
SERVERS = {
    "describe_dataset": "mcp_data", "read_crm": "mcp_data", "read_erp": "mcp_data", "query_gold": "mcp_data", "get_lineage": "mcp_data",
    "search_documents": "mcp_knowledge", "get_document": "mcp_knowledge",
    "create_credit_request": "mcp_actions",
}


def headers(server, user_token, traceparent=None):
    """Hai danh tính tách riêng: virtual key cho gateway, JWT người dùng cho đúng một MCP server."""
    return {
        "Authorization": f"Bearer {os.environ.get('LITELLM_API_KEY', '')}",
        "x-mcp-servers": server,
        f"x-mcp-{server}-authorization": f"Bearer {user_token}",
        "traceparent": mcp_client.traceparent(traceparent),
    }


async def call(tool, arguments, user_token, traceparent=None):
    server = SERVERS[tool]
    return await mcp_client.call_tool(URL, headers(server, user_token, traceparent), f"{server}-{tool}", arguments, TIMEOUT)


_listed = {"at": 0.0, "tools": {}}


async def tools(user_token, traceparent=None):
    """{tên ngắn: (mô tả, JSON schema)} đọc từ LiteLLM, nhớ lại năm phút. Danh sách giống nhau với mọi vai trò nên dùng chung được;
    quyền được kiểm ở từng lời gọi, không dựa vào danh sách này."""
    if not _listed["tools"] or time.monotonic() - _listed["at"] > LIST_TTL:
        merged = {"x-mcp-servers": ",".join(sorted(set(SERVERS.values())))}
        for server in set(SERVERS.values()):
            merged = headers(server, user_token, traceparent) | merged
        found = await mcp_client.list_tools(URL, merged, TIMEOUT)
        wanted = {f"{server}-{name}": name for name, server in SERVERS.items()}
        listed = {wanted[name]: value for name, value in found.items() if name in wanted}
        if missing := sorted(set(SERVERS) - set(listed)):
            raise mcp_client.ToolCallError("gateway", f"gateway thiếu công cụ: {', '.join(missing)}")
        _listed.update(at=time.monotonic(), tools=listed)
    return _listed["tools"]
