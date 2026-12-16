"""Phần dùng chung của CP4: tự ký JWT bằng thư viện chuẩn, gọi dịch vụ từ host, gọi MCP và A2A qua SDK trong container."""
import base64
import hashlib
import hmac
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / name) for name in ("cp3", "cp2", "cp1")]
from harness import SECRETS, docker_exec, http  # noqa: E402

AGENT_API, RESEARCH = "http://127.0.0.1:28101", "http://127.0.0.1:28111"
GATEWAY = "http://litellm:4000/mcp"  # nhìn từ trong mạng Docker
# dịch vụ -> (cổng host, tên khai báo ở LiteLLM, các tool)
MCP = {
    "mcp-data": (28112, "mcp_data", ("describe_dataset", "read_crm", "read_erp", "query_gold", "get_lineage")),
    "mcp-knowledge": (28113, "mcp_knowledge", ("search_documents", "get_document")),
    "mcp-actions": (28114, "mcp_actions", ("create_credit_request",)),
}
# Chép tay từ docs/API-SPEC.md, không import từ mã đang kiểm.
READERS = {"viewer", "analyst", "admin"}
MATRIX = {
    "describe_dataset": READERS | {"research"}, "read_crm": READERS, "read_erp": {"analyst", "admin"}, "query_gold": READERS, "get_lineage": READERS,
    "search_documents": READERS | {"research"}, "get_document": READERS | {"research"}, "create_credit_request": {"analyst", "admin"},
    "run_python": READERS, "ask_research_agent": {"analyst", "admin"},
}
ROLES = ("viewer", "analyst", "admin", "research")
SERVER_OF = {tool: service for service, (_, _, tools) in MCP.items() for tool in tools}
CLIENT = (Path(__file__).parent / "client.py").read_text(encoding="utf-8")


def sign(claims, secret=None, alg="HS256"):
    encode = lambda data: base64.urlsafe_b64encode(data).rstrip(b"=")  # noqa: E731
    head = encode(json.dumps({"alg": alg, "typ": "JWT"}).encode()) + b"." + encode(json.dumps(claims).encode())
    digest = {"HS256": hashlib.sha256, "HS512": hashlib.sha512}.get(alg)
    tail = encode(hmac.new((secret or SECRETS["JWT_SECRET"]).encode(), head, digest).digest()) if digest else b""
    return (head + b"." + tail).decode()


def claims(role="analyst", **changes):
    """Claims hợp lệ. Giá trị None nghĩa là bỏ hẳn claim đó."""
    now = int(time.time())
    merged = {"iss": "vin-day28", "sub": f"cp4-{role}", "role": role, "iat": now, "exp": now + 600} | changes
    return {key: value for key, value in merged.items() if value is not None}


def token(role):
    return sign(claims(role))


def bearer(value):
    return {"Authorization": f"Bearer {value}"}


def bad_tokens():
    """{mô tả: (header Authorization hoặc None, mã HTTP phải trả)}."""
    good, now = token("analyst"), int(time.time())
    head, body, tail = good.split(".")
    admin = sign(claims("admin"), secret="x" * 48).split(".")[1]
    cases = {
        "không có header": (None, 401), "không phải Bearer": (f"Basic {good}", 401), "chuỗi bất kỳ": ("Bearer abc", 401),
        "ký bằng khóa khác": (f"Bearer {sign(claims(), secret='x' * 48)}", 401),
        "sửa role thành admin, giữ chữ ký cũ": (f"Bearer {head}.{admin}.{tail}", 401),
        "sai issuer": (f"Bearer {sign(claims(iss='noi-khac'))}", 401), "hết hạn": (f"Bearer {sign(claims(iat=now - 7200, exp=now - 3600))}", 401),
        "alg none": (f"Bearer {sign(claims(), alg='none')}", 401), "alg HS512": (f"Bearer {sign(claims(), alg='HS512')}", 401),
        "role lạ": (f"Bearer {sign(claims('giam_doc'))}", 403),
    }
    for name in ("iss", "sub", "role", "iat", "exp"):
        cases[f"thiếu claim {name}"] = (f"Bearer {sign(claims(**{name: None}))}", 401)
    return cases


def api(method, path, body=None, value=None, headers=None):
    """Gọi agent-api từ host. Trả (mã HTTP, JSON hoặc chuỗi)."""
    status, _, text = http(method, AGENT_API + path, body, (bearer(value) if value else {}) | (headers or {}), timeout=40)
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


def tool(role, name, /, **args):
    """Gọi tool đúng đường của người dùng: agent-api, rồi LiteLLM /mcp, rồi MCP server."""
    return api("POST", "/tools/call", {"tool": name, "args": args}, token(role))


def detail(body):
    return body["detail"]["code"] if isinstance(body, dict) and isinstance(body.get("detail"), dict) else body


def client(*groups):
    """Chạy các nhóm bước bằng SDK trong container. JWT đi qua stdin nên không lộ trên dòng lệnh."""
    total = sum(max(step["timeout"] for step in group) + 10 for group in groups)
    result = docker_exec("agent-api", "python", "-W", "ignore", "-c", CLIENT, stdin=json.dumps(groups), timeout=total + 30)
    if result.returncode:
        raise RuntimeError(f"client trong container lỗi: {result.stderr.strip()[-400:]}")
    return json.loads(result.stdout)


def via_gateway(jwt, name=None, arguments=None, servers=None, key="LITELLM_KEY_AGENT_API", **more):
    """Một bước MCP qua LiteLLM. jwt được gửi riêng cho từng server bằng header x-mcp-<server>-authorization."""
    names = servers or ([MCP[SERVER_OF[name]][1]] if name else [server for _, server, _ in MCP.values()])
    headers = bearer(SECRETS.get(key, key)) | {f"x-mcp-{server}-authorization": f"Bearer {jwt}" for server in names if jwt}
    step = {"kind": "mcp", "url": GATEWAY, "headers": headers | more.pop("extra", {}), "timeout": 30, **more}
    return step | ({"name": f"{names[0]}-{name}", "arguments": arguments or {}} if name else {})


def direct(service, jwt, name=None, arguments=None, **more):
    """Một bước MCP gọi thẳng server, không qua LiteLLM."""
    headers = (bearer(jwt) if jwt else {}) | more.pop("extra", {})
    return {"kind": "mcp", "url": f"http://{service}:8000/mcp", "headers": headers, "timeout": 30, **more} | ({"name": name, "arguments": arguments or {}} if name else {})


def code(result):
    """Mã lỗi có cấu trúc của một lời gọi MCP, None nếu không có."""
    return ((result.get("body") or {}).get("error") or {}).get("code") if result.get("is_error") else None


def samples(text):
    """{tên{nhãn}: giá trị} của một trang metrics Prometheus."""
    return {match[1]: float(match[2]) for match in re.finditer(r"^([a-z0-9_]+(?:\{[^}]*\})?) (\S+)$", text, re.M)}


def scrape(port):
    status, _, text = http("GET", f"http://127.0.0.1:{port}/metrics", headers=bearer(SECRETS["METRICS_TOKEN"]))
    return samples(text) if status == 200 else {}
