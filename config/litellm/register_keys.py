"""Đăng ký virtual key cho từng service. Chạy trong container litellm-init ở mỗi lần make up.

Giá trị key do scripts/init_env.py sinh sẵn trong .env, script này chỉ khai báo với LiteLLM. Vì vậy chạy lại
không tạo key trùng, không đổi key, và mất database thì key cũ vẫn dùng lại được. Không in giá trị key.
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ["LITELLM_URL"]
# alias: (biến môi trường, model được gọi, ngân sách USD)
KEYS = {
    "agent-api": ("LITELLM_KEY_AGENT_API", ["llm"], 1.0),
    "research-agent": ("LITELLM_KEY_RESEARCH_AGENT", ["llm"], 0.5),
    # LiteLLM bỏ qua kiểm tra ngân sách với model chi phí 0 như embed. Mức 0,1 USD chỉ có tác dụng nếu sau này
    # alias embed trỏ sang dịch vụ tính phí. Chốt chặn chính của hai key này là chỉ được gọi embed.
    "pipeline": ("LITELLM_KEY_PIPELINE", ["embed"], 0.1),
    "mcp-knowledge": ("LITELLM_KEY_MCP_KNOWLEDGE", ["embed"], 0.1),
}
# Chỉ agent-api gọi MCP qua gateway. Key khác dùng /mcp sẽ không thấy server nào.
MCP_SERVERS = {"agent-api": ["mcp_actions", "mcp_data", "mcp_knowledge"]}


def call(method, path, body=None):
    request = urllib.request.Request(
        BASE + path, method=method, data=json.dumps(body).encode() if body else None,
        headers={"Authorization": f"Bearer {os.environ['LITELLM_MASTER_KEY']}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, {}


def matches(info, wanted):
    servers = sorted((info.get("object_permission") or {}).get("mcp_servers") or [])
    return servers == wanted["object_permission"]["mcp_servers"] and all(info.get(k) == v for k, v in wanted.items() if k != "object_permission")


for alias, (variable, models, budget) in KEYS.items():
    wanted = {"key_alias": alias, "models": models, "max_budget": budget, "object_permission": {"mcp_servers": MCP_SERVERS.get(alias, [])}}
    status, found = call("GET", "/key/info?" + urllib.parse.urlencode({"key": os.environ[variable]}))
    if status == 404:
        status, _ = call("POST", "/key/generate", {"key": os.environ[variable], **wanted})
        action = "đã tạo"
    elif status == 200 and not matches(found["info"], wanted):
        status, _ = call("POST", "/key/update", {"key": os.environ[variable], **wanted})
        action = "đã cập nhật"
    else:
        action = "đã có, giữ nguyên"
    if status != 200:
        sys.exit(f"{alias}: LiteLLM trả HTTP {status}")
    print(f"{alias}: {action} (model {', '.join(models)}, ngân sách {budget} USD, MCP: {', '.join(MCP_SERVERS.get(alias, [])) or 'không'})")
