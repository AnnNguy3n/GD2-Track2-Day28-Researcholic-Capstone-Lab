"""Phần dùng chung của CP5. Dùng lại cách ký JWT, gọi API và đọc sự thật của CP4."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "cp4"))
import gateway as cp4  # noqa: E402, module này tự thêm đường dẫn tới cp1, cp2, cp3
from harness import SECRETS, containers, docker_exec, http  # noqa: E402,F401
from postgres import admin_sql  # noqa: E402
from readonly import rows, value  # noqa: E402,F401

sys.path.extend([str(ROOT / "services"), str(ROOT / "libs")])
from agent_api import intent  # noqa: E402

REQUESTS = "SELECT count(*) FROM erp.credit_requests"


def test_key(sub, thread, account, amount, reason):
    return intent.key(f"{sub}:{thread}", {"account_id": account, "requested_vnd": amount, "reason": reason})


def remove_request(key):
    """Chỉ xóa theo khóa băm của chính hội thoại thử."""
    import re
    if not re.fullmatch(r"chat-[0-9a-f]{48}", key):
        raise ValueError("Khóa thử không hợp lệ")
    result = admin_sql("capstone", f"DELETE FROM erp.credit_requests WHERE idempotency_key = '{key}'")
    result.check_returncode()


class Person:
    """Một người dùng có JWT riêng. base là hàm trả địa chỉ agent-api, vì cổng của bản tạm đổi sau khi khởi động lại."""

    def __init__(self, role, sub, base=lambda: cp4.AGENT_API):
        self.role, self.sub, self.base = role, sub, base
        self.token = cp4.sign(cp4.claims(role, sub=sub, exp=2**31))

    def call(self, method, path, body=None, timeout=200, **headers):
        status, _, text = http(method, self.base() + path, body, cp4.bearer(self.token) | headers, timeout=timeout)
        try:
            return status, json.loads(text)
        except ValueError:
            return status, text

    def chat(self, message, thread=None, **headers):
        return self.call("POST", "/chat", {"message": message} | ({"thread_id": thread} if thread else {}), **headers)

    def resume(self, thread, approve=True, **extra):
        return self.call("POST", "/chat/resume", {"thread_id": thread, "approve": approve} | extra)

    def thread(self, thread):
        return self.call("GET", f"/threads/{thread}")

    def tool(self, name, **args):
        return self.call("POST", "/tools/call", {"tool": name, "args": args})


def agent_sql(sql):
    """Đọc database agent bằng quyền quản trị."""
    result = admin_sql("agent", sql)
    if result.returncode:
        raise RuntimeError(result.stderr.strip()[:200])
    return result.stdout.strip()


def forget(prefix):
    """Xóa hội thoại thử. prefix là phần đầu của sub, chỉ do test đặt ra."""
    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
        agent_sql(f"DELETE FROM {table} WHERE thread_id LIKE '{prefix}%'")


def leftovers():
    """Container tạm của sandbox còn sót, đúng phạm vi của project đang kiểm."""
    scope = next(iter(containers()["agent-api"]["networks"])).rsplit("_", 1)[0]
    return subprocess.run(["docker", "ps", "-aq", "--filter", f"label=day28.sandbox={scope}"], capture_output=True, text=True, check=True).stdout.split()


def runner(method, path, body=None, token=None, service="agent-api"):
    """Gọi sandbox-runner từ trong mạng Docker, vì dịch vụ này không có cổng trên máy host."""
    script = ("import json, sys, urllib.request as u, urllib.error as e\n"
              "q = json.load(sys.stdin)\n"
              "r = u.Request('http://sandbox-runner:8000' + q['path'], json.dumps(q['body']).encode() if q['body'] is not None else None, q['headers'], method=q['method'])\n"
              "try: a = u.urlopen(r, timeout=40); print(json.dumps([a.status, a.read().decode()]))\n"
              "except e.HTTPError as x: print(json.dumps([x.code, x.read().decode()]))\n"
              "except OSError as x: print(json.dumps([0, str(x)]))")
    headers = {"Content-Type": "application/json"} | ({"Authorization": f"Bearer {token}"} if token else {})
    result = docker_exec(service, "python", "-c", script, stdin=json.dumps({"method": method, "path": path, "body": body, "headers": headers}))
    status, text = json.loads(result.stdout)
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


def primes_below(limit):
    return sum(all(n % d for d in range(2, int(n**0.5) + 1)) for n in range(2, limit))
