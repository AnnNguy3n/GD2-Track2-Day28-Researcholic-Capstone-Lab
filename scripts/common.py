"""Tiện ích dùng chung cho script và test. Chỉ dùng thư viện chuẩn, Python 3.11+."""
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit(f"Cần Python 3.11 trở lên, đang dùng {sys.version.split()[0]}. Ví dụ: make up PYTHON=/duong/dan/python3.12")

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
LLM_ENV_FILE = ROOT / ".llm.env"
# Mặc định phải trùng với PROFILES trong Makefile.
PROFILES = os.environ.get("PROFILES", "core data agents observability").replace(",", " ").split()

# In ngay từng dòng để đọc được tiến độ khi ghi qua pipe.
sys.stdout.reconfigure(line_buffering=True, encoding="utf-8")


def die(message):
    sys.exit(f"LỖI: {redact(message)}")


def read_env(path):
    """Đọc KEY=VALUE như dữ liệu thuần, không chạy tệp bí mật qua shell."""
    values = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            match = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)", line)
            if match:
                value = match[2].strip()
                if value[:1] in ("'", '"') and value[-1:] == value[:1] and len(value) > 1:
                    value = value[1:-1]
                values[match[1]] = value
    return values


def redact(text):
    """Che mọi bí mật đang có trong .env, .llm.env và các dạng token thường gặp."""
    secrets = {v for k, v in (read_env(ENV_FILE) | read_env(LLM_ENV_FILE)).items() if k != "LLM_MODEL" and len(v) >= 8}
    for secret in sorted(secrets, key=len, reverse=True):
        text = text.replace(secret, "***")
    text = re.sub(r"(://[^\s:/@]+:)[^\s@]+@", r"\1***@", text)
    text = re.sub(r"(?i)(bearer\s+)[^\s\"']+", r"\1***", text)
    text = re.sub(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*", "***", text)  # JWT
    return re.sub(r"\b(?:sk|pk)-[A-Za-z0-9_*.-]{6,}", "***", text)


def compose_env(profiles):
    """Bỏ biến trùng tên đang export trong shell để container và test cùng dùng một giá trị từ .env."""
    secret_names = read_env(ENV_FILE).keys() | read_env(LLM_ENV_FILE).keys()
    env = {k: v for k, v in os.environ.items() if k not in secret_names}
    env["COMPOSE_PROFILES"] = profiles
    # Tính theo PROFILES chứ không theo tham số profiles, nên make status hay make db-init không đổi cấu hình scheduler.
    env["DAY28_DOCS_ENABLED"] = str("agents" in PROFILES).lower()
    env["DAY28_TRACING_DISABLED"] = str("observability" not in PROFILES).lower()
    return env


def compose(*args, profiles="*", **kwargs):
    kwargs.setdefault("text", True)
    return subprocess.run(["docker", "compose", *args], cwd=ROOT, env=compose_env(profiles), **kwargs)


def containers():
    """{service: thông tin} của project. Chỉ lấy trường cần thiết, không chạm vào giá trị biến môi trường."""
    listed = compose("ps", "-aq", capture_output=True)
    if listed.returncode:
        die(f"docker compose ps thất bại: {listed.stderr.strip()}")
    ids = listed.stdout.split()
    if not ids:
        return {}
    template = (
        '{"id":{{json .ID}},"service":{{json (index .Config.Labels "com.docker.compose.service")}},'
        '"oneshot":{{json (index .Config.Labels "day28.oneshot")}},"image":{{json .Config.Image}},'
        '"status":{{json .State.Status}},"started":{{json .State.StartedAt}},"exit":{{.State.ExitCode}},"oom":{{.State.OOMKilled}},'
        '"restarts":{{.RestartCount}},"health":{{if .State.Health}}{{json .State.Health.Status}}{{else}}null{{end}},'
        '"memory":{{.HostConfig.Memory}},"ports":{{json .HostConfig.PortBindings}},'
        '"networks":{{json .NetworkSettings.Networks}},"mounts":{{json .Mounts}}}'
    )
    output = subprocess.run(["docker", "inspect", "-f", template, *ids], capture_output=True, text=True)
    if output.returncode:
        die(f"docker inspect thất bại: {output.stderr.strip()[:300]}")
    rows = [json.loads(line) for line in output.stdout.splitlines()]
    return {row["service"]: row for row in rows}


def http(method, url, body=None, headers=None, timeout=15):
    """Trả (mã HTTP, header, nội dung). Mã 0 nghĩa là không kết nối được."""
    data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
    headers = {"Content-Type": "application/json", **(headers or {})}
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    # Bỏ qua proxy của máy: mọi địa chỉ ở đây đều là 127.0.0.1.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.headers, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read().decode("utf-8", "replace")
    except OSError as error:
        return 0, {}, str(error)
