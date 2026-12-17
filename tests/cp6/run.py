"""Chạy kiểm tra CP6: python tests/cp6/run.py slo|verify|test|recovery|live.

slo      : luật SLO bằng promtool với thời gian giả lập. Không cần hệ đang chạy.
verify   : chỉ đọc. Target, luật, dashboard, Langfuse, quyền và bí mật.
test     : gửi lưu lượng thật rồi đối chiếu Prometheus, Grafana và Langfuse. Không dừng dịch vụ, không gọi LLM tính phí.
recovery : dừng pipeline hơn 15 phút trên project test riêng, xem cảnh báo bật rồi tắt.
live     : một lượt /chat bằng mô hình THẬT, CÓ TÍNH PHÍ. Chỉ chạy khi đặt SKIP_CHAT=0.
"""
import os
import sys
import time
import unittest

import obs  # noqa: F401, đặt trước để có đường dẫn tới tests/cp1 đến cp5
import drill
import paid
import slo
import stack
import traffic
from common import PROFILES
from harness import Suite


def regression(t):
    import test_checks
    suite = unittest.defaultTestLoader.loadTestsFromModule(test_checks)
    result = unittest.TextTestRunner().run(suite)
    t.check("kiểm tra ngân sách, chi phí và lỗi dashboard", result.wasSuccessful() and result.testsRun > 0, f"{result.testsRun} ca")


MODES = {
    "slo": [("Luật SLO với thời gian giả lập", slo.check)],
    "verify": [("Kiểm thử hồi quy", regression), ("Luật SLO với thời gian giả lập", slo.check), ("Container, mạng, quyền, RAM", stack.services), ("Target của Prometheus", stack.targets), ("Luật đang chạy", stack.rules),
               ("Grafana", stack.grafana), ("Langfuse", stack.langfuse_stack), ("Bí mật", stack.secrets)],
    "test": [("Công cụ và sandbox", traffic.tools), ("Thay đổi ở nguồn đi tới số đo", traffic.cdc), ("Hội thoại, trace và SLO", traffic.conversation), ("Từng panel của dashboard", traffic.dashboard)],
    "recovery": [("Langfuse tắt thì chat vẫn chạy", drill.without_langfuse), ("Dừng pipeline rồi phục hồi", drill.pipeline)],
    "live": [("Một lượt chat bằng mô hình thật", paid.one_turn)],
}
NEEDS_AGENTS = {traffic.tools, traffic.conversation, traffic.dashboard, paid.one_turn}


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
    print(f"KIỂM TRA CP6: {sys.argv[1]}")
    suite = Suite()
    for title, function in MODES[sys.argv[1]]:
        if "observability" not in PROFILES and function is not slo.check:
            suite.skip(title, "không bật profile observability")
        elif function in NEEDS_AGENTS and "agents" not in PROFILES:
            suite.skip(title, "không bật profile agents")
        elif function is paid.one_turn and os.environ.get("SKIP_CHAT", "1") != "0":
            suite.skip(title, "lượt này gọi mô hình tính phí, chỉ chạy khi đặt SKIP_CHAT=0")
        else:
            suite.run(title, timed(function))
    suite.finish()
