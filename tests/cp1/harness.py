"""Khung kiểm tra nhỏ cho CP1: ghi từng assertion, tổng kết và trả mã thoát."""
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from common import ENV_FILE, compose, containers, die, http, read_env, redact  # noqa: E402,F401

if not ENV_FILE.exists():
    die("chưa có .env. Chạy make up trước.")
SECRETS = read_env(ENV_FILE)


class Suite:
    def __init__(self):
        self.passed, self.failed, self.skipped = 0, [], []

    def run(self, title, function):
        print(f"\n## {title}")
        try:
            function(self)
        except Exception as error:  # một nhóm hỏng không được che kết quả của nhóm khác
            self.check(f"{title}: chạy hết các bước", False, f"{type(error).__name__}: {error}")

    def check(self, name, ok, detail=""):
        self.passed += bool(ok)
        if not ok:
            self.failed.append(name)
        detail = " ".join(str(detail).split())
        print(redact(f"  {'ĐẠT ' if ok else 'RỚT '} {name}" + (f" | {detail}" if detail != "" else "")))
        return ok

    def skip(self, name, reason):
        self.skipped.append(name)
        print(f"  BỎ QUA {name} | {reason}")

    def finish(self):
        print(f"\nTỔNG KẾT: {self.passed} đạt, {len(self.failed)} rớt, {len(self.skipped)} bỏ qua")
        for name in self.failed:
            print(f"  RỚT: {name}")
        for name in self.skipped:
            print(f"  CHƯA KIỂM: {name}")
        raise SystemExit(1 if self.failed else 0)


def unique(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def docker_exec(service, *command, env=None, stdin=None, timeout=60):
    """Chạy lệnh trong container. Bí mật đi qua biến môi trường của tiến trình, không nằm trên dòng lệnh."""
    container = containers()[service]["id"]
    names = [flag for name in (env or {}) for flag in ("-e", name)]
    return subprocess.run(["docker", "exec", "-i", *names, container, *command], input=stdin, text=True,
                          capture_output=True, timeout=timeout, env={**os.environ, **(env or {})})


def wait_for(function, seconds, interval=5):
    """Gọi lại function tới khi có kết quả khác rỗng hoặc hết giờ. Trả (kết quả, số giây đã chờ)."""
    started = time.monotonic()
    while True:
        value = function()
        elapsed = time.monotonic() - started
        if value or elapsed >= seconds:
            return value, elapsed
        time.sleep(interval)
