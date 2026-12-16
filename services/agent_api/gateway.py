"""Đường duy nhất từ agent-api tới MCP: endpoint /mcp của LiteLLM. Gateway lỗi thì báo lỗi, không gọi thẳng MCP server."""
import os

from day28_common import mcp_client

URL = os.environ.get("LITELLM_URL", "http://litellm:4000") + "/mcp"
TIMEOUT = 30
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
