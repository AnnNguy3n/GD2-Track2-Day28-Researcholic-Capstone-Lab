"""Chạy kiểm tra CP4: python tests/cp4/run.py verify|test|live.

verify : chỉ đọc. Đăng nhập, JWT, ma trận quyền, MCP qua LiteLLM, so kết quả tool với nguồn, agent card, metrics.
test   : unit test, ghi ERP có khóa idempotency và A2A với LLM giả lập. Ghi vài yêu cầu thử rồi xóa.
live   : một câu hỏi A2A bằng LLM thật, CÓ TÍNH PHÍ. SKIP_CHAT=1 thì bỏ qua.
verify và test không gọi LLM tính phí. Không bật profile agents thì bỏ qua tất cả.
"""
import sys
import time

import gateway  # noqa: F401, đặt trước để có đường dẫn tới tests/cp1, cp2, cp3
import integration
import readonly
from common import PROFILES
from harness import Suite

MODES = {
    "verify": [("Container, mạng và bí mật", readonly.services), ("Đăng nhập", readonly.login), ("JWT hỏng", readonly.jwt), ("MCP qua LiteLLM", readonly.gateway),
               ("Không lẫn quyền giữa người dùng", readonly.isolation), ("Viewer đọc ERP", readonly.erp_denied), ("Ma trận quyền", readonly.matrix),
               ("Tool đọc so với nguồn", readonly.business), ("Giới hạn đầu vào", readonly.bounds), ("Tài liệu theo vai trò", readonly.knowledge),
               ("A2A: agent card và token", readonly.agent_card), ("Metrics, vết và log", readonly.observability)],
    "test": [("Unit test trong image", integration.unit), ("Ghi ERP và idempotency", integration.writes), ("A2A với LLM giả lập", integration.research),
             ("Gateway hỏng", integration.gateway_down)],
    "live": [("A2A với LLM thật", integration.live)],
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
    if len(sys.argv) != 2 or sys.argv[1] not in MODES:
        sys.exit(__doc__)
    print(f"KIỂM TRA CP4: {sys.argv[1]}")
    suite = Suite()
    for title, function in MODES[sys.argv[1]]:
        if "agents" in PROFILES:
            suite.run(title, timed(function))
        else:
            suite.skip(title, "không bật profile agents")
    suite.finish()
