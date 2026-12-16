"""Đăng ký connector Debezium rồi chờ tới khi nó thực sự chạy. Dùng python3 có sẵn trong image Connect.

Chạy lại an toàn: cấu hình không đổi thì không gửi gì, nên connector không khởi động lại và offset giữ nguyên.
Không có lệnh nào ở đây xóa connector, offset hay replication slot.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

URL = os.environ.get("CONNECT_URL", "http://connect:8083")
TIMEOUT = int(os.environ.get("REGISTER_TIMEOUT", "180"))
NAME = "vin-postgres"
# Về heartbeat trong tệp JSON (JSON không có chỗ ghi chú): LiteLLM, Airflow và Langfuse ghi vào cùng máy chủ Postgres. Nếu ba
# bảng nguồn đứng yên, slot sẽ giữ mọi WAL đó. pg_logical_emit_message đẩy slot tiến lên mà cdc không cần quyền ghi bảng nào.
# Tham số đầu phải là true (trong transaction): với false, offset đứng yên sau khi Connect khởi động lại.
CONFIG = json.loads(Path(__file__).with_name(f"{NAME}.json").read_text(encoding="utf-8"))
deadline = time.monotonic() + TIMEOUT


def fail(message):
    # Thông báo lỗi của Connect có thể kèm chuỗi kết nối. Chỉ giữ phần đầu và che mật khẩu.
    secret = os.environ.get("CDC_PASSWORD")
    message = message.replace(secret, "***") if secret else message
    message = re.sub(r"(?i)(password[\"'=:\s]+)[^\s,;&\"']+", r"\1***", message)
    sys.exit(f"register-cdc: LỖI: {message[:600]}")


def call(method, path, body=None):
    """Trả (mã HTTP, JSON hoặc chuỗi). Mã 0 nghĩa là chưa kết nối được."""
    request = urllib.request.Request(URL + path, method=method, headers={"Content-Type": "application/json"},
                                     data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status, text = response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        status, text = error.code, error.read().decode("utf-8", "replace")
    except OSError as error:
        return 0, str(error)
    try:
        return status, json.loads(text) if text else None
    except ValueError:
        return status, text


def wait_for(description, probe):
    """Gọi probe tới khi có kết quả. 409 (Connect đang cân bằng lại) và lỗi mạng chỉ là trạng thái tạm thời."""
    last = None
    while time.monotonic() < deadline:
        result, last = probe()
        if result is not None:
            return result
        time.sleep(1)
    fail(f"quá {TIMEOUT} giây khi chờ {description}. Trạng thái cuối: {last}")


def rest_ready():
    status, body = call("GET", "/connectors")
    return (body if status == 200 else None), f"HTTP {status}"


def apply_config():
    status, current = call("GET", f"/connectors/{NAME}/config")
    if status not in (200, 404):
        return None, f"đọc cấu hình: HTTP {status}"
    if status == 200:
        current.pop("name", None)
        if current == CONFIG:
            return "đã đăng ký từ trước, cấu hình không đổi", None
    put, body = call("PUT", f"/connectors/{NAME}/config", CONFIG)
    if put in (200, 201):
        return "đã tạo connector" if put == 201 else "đã cập nhật cấu hình, giữ offset cũ", None
    if put in (0, 409) or put >= 500:
        return None, f"gửi cấu hình: HTTP {put}"
    fail(f"Connect từ chối cấu hình, HTTP {put}: {body.get('message', '') if isinstance(body, dict) else body}")


def running():
    """RUNNING ba lần liền, vì task có thể báo RUNNING rồi mới FAILED khi không nối được Postgres."""
    global streak, restarted
    status, body = call("GET", f"/connectors/{NAME}/status")
    if status != 200:
        streak = 0
        return None, f"HTTP {status}"
    parts = [body["connector"], *body["tasks"]]
    states = [part["state"] for part in parts]
    if "FAILED" in states:
        streak = 0
        if restarted:
            trace = next(part.get("trace", "") for part in parts if part["state"] == "FAILED")
            causes = [line.strip() for line in trace.splitlines() if not line.startswith("\tat ")]
            fail(f"connector hỏng sau một lần khởi động lại: {' | '.join(causes)}")
        # Task hỏng từ trước (ví dụ Postgres vừa tắt) không tự phục hồi. Thử đúng một lần.
        restarted = True
        print("register-cdc: có thành phần FAILED, khởi động lại phần hỏng một lần")
        call("POST", f"/connectors/{NAME}/restart?includeTasks=true&onlyFailed=true")
        time.sleep(2)
        return None, "FAILED"
    streak = streak + 1 if body["tasks"] and set(states) == {"RUNNING"} else 0
    return (len(body["tasks"]) if streak >= 3 else None), ", ".join(states)


def streaming():
    """Đã qua snapshot và lsn trong offset tiến thêm so với lần đọc đầu. RUNNING là chưa đủ: nếu Kafka chết trong lúc Connect
    vẫn chạy, task cũ có thể giữ slot khiến task mới không đọc được gì. Heartbeat làm lsn tiến mỗi 10 giây kể cả khi không ai
    sửa dữ liệu, nên bước này thường mất 10 đến 20 giây."""
    global first_lsn
    status, body = call("GET", f"/connectors/{NAME}/offsets")
    offset = (body["offsets"][0]["offset"] or {}) if status == 200 and body["offsets"] else {}
    lsn = offset.get("lsn")
    if not lsn or (offset.get("snapshot") and offset.get("snapshot_completed") not in (True, "true")):
        return None, "chưa xong snapshot"
    first_lsn = first_lsn or lsn
    return (True if lsn != first_lsn else None), (
        "snapshot đã xong nhưng offset đứng yên. Nếu Kafka hoặc Postgres vừa gặp sự cố, chạy make stop rồi make up "
        "để Connect mở lại phiên đọc WAL")


streak, restarted, first_lsn = 0, False, None
wait_for("REST API của Connect", rest_ready)
print(f"register-cdc: {NAME}: {wait_for('đăng ký connector', apply_config)}")
tasks = wait_for("connector và task RUNNING", running)
print(f"register-cdc: connector RUNNING, {tasks} task RUNNING")
wait_for("snapshot xong và offset tiến", streaming)
print("register-cdc: snapshot đã xong, đang theo dõi WAL")
