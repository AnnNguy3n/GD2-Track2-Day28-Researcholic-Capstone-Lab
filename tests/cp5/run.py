"""Chạy kiểm tra CP5: python tests/cp5/run.py verify|test|case <số>|cost.

verify    : chỉ đọc. Sandbox thật, xác thực của /chat, bảng checkpoint, metrics.
test      : unit test, sandbox và hội thoại với phần sinh văn bản MÔ PHỎNG. Ghi vài yêu cầu thử rồi xóa. Không gọi LLM tính phí.
case <số> : một ca của tests/ACCEPTANCE.md bằng mô hình THẬT, CÓ TÍNH PHÍ. Chỉ chạy khi đặt SKIP_CHAT=0.
cost      : đọc sổ chi tiêu mô hình của LiteLLM.
"""
import os
import subprocess
import sys
import time

import base  # noqa: F401, đặt trước để có đường dẫn tới tests/cp1 đến cp4
import api
import live
import sandbox
import simulated
from common import PROFILES
from harness import Suite, containers


def unit(t):
    image = containers()["sandbox-runner"]["image"]
    result = subprocess.run(["docker", "run", "--rm", "--network", "none", "--read-only", image, "python", "-W", "ignore", "-m", "unittest", "discover", "-s", "sandbox_runner/tests", "-t", "."],
                            capture_output=True, text=True, timeout=120)
    summary = [line for line in result.stderr.splitlines() if line.startswith(("Ran ", "OK", "FAILED", "FAIL:", "ERROR:"))]
    t.check("unit test sandbox_runner/tests", result.returncode == 0 and "OK" in summary, "; ".join(summary) or result.stderr[-300:])


MODES = {
    "verify": [("Sandbox", sandbox.verify), ("Đường dẫn hội thoại", api.endpoints), ("Bộ nhớ", api.memory), ("Metrics", api.metrics)],
    "test": [("Unit test trong image", unit), ("Sandbox: kết quả và lỗi thật", sandbox.behaviour), ("Sandbox: cấu hình container", sandbox.flags), ("Sandbox: runner bị tắt đột ngột", sandbox.crash),
             ("Hội thoại với mô hình mô phỏng", simulated.everything)],
    "cost": [("Chi tiêu mô hình", live.cost)],
}


def timed(function):
    def wrapper(t):
        started = time.monotonic()
        try:
            function(t)
        finally:
            print(f"  ({time.monotonic() - started:.1f} giây)")
    return wrapper


if __name__ == "__main__":
    case = sys.argv[1:2] == ["case"] and len(sys.argv) == 3 and sys.argv[2] in live.CASES
    if not case and (len(sys.argv) != 2 or sys.argv[1] not in MODES):
        sys.exit(__doc__)
    print(f"KIỂM TRA CP5: {' '.join(sys.argv[1:])}")
    suite = Suite()
    steps = [(f"Ca {sys.argv[2]}: {live.CASES[sys.argv[2]][0]}", live.runner(sys.argv[2]))] if case else MODES[sys.argv[1]]
    for title, function in steps:
        if "agents" not in PROFILES:
            suite.skip(title, "không bật profile agents")
        elif case and os.environ.get("SKIP_CHAT", "1") != "0":
            suite.skip(title, "ca này gọi mô hình tính phí, chỉ chạy khi đặt SKIP_CHAT=0")
        else:
            suite.run(title, timed(function))
    suite.finish()
