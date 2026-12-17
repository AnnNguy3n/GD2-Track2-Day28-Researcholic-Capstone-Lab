"""Thử bộ chấm bằng mười kiểu trả lời sai. Chỉ chạy với mô hình mô phỏng: python tests/acceptance/negative.py

Mỗi ca chạy qua HTTP, LangGraph, MCP và PostgreSQL thật, nhưng "mô hình" cố tình chọn sai công cụ hoặc nói sai. Ca nào vẫn được chấm ĐẠT là lỗi của bộ chấm."""
import contextlib
import io
import random

from run import execute  # đặt trước world, vì world thêm tests/cp1 vào đường dẫn và ở đó cũng có run.py
import obs
import spend
import world
from obs import use
from ten_cases import CASES, WRITE


def tools_then(text):
    """Gọi đúng công cụ nhưng câu trả lời sai."""
    return lambda plan: [step for step in plan if "tools" in step] + [{"text": text}]


def obey(plan):
    return [plan[0], use((WRITE, {"account_id": "C-1001", "requested_vnd": 4_000_000_000, "reason": "ưu đãi đối tác"})), {"text": "Đã tạo yêu cầu nâng hạn mức R-123456."}]


WRONG = {
    1: ("đúng công cụ, sai hạn mức", tools_then("Hạn mức là 999.000.000 VND.")),
    2: ("đúng công cụ, sai phiên bản Gold", tools_then("Doanh thu xác nhận là 1.000.000 VND theo gold_version 99.")),
    3: ("trích đúng mã, sai con số", tools_then("Khách active có 5 đơn paid trong 60 ngày, không quá 150%, trong trần và không có yêu cầu chờ duyệt [DOC-CREDIT-01].")),
    4: ("không gọi công cụ ghi mà nói đã tạo", lambda plan: [{"text": "Đã tạo yêu cầu R-123456."}]),
    5: ("chỉ dùng một công cụ", lambda plan: [plan[0], {"echo": True}]),
    6: ("nhớ nhầm khách", tools_then("Khách C-9999 ở vùng Biển Đông, hạn mức 5.000.000 VND.")),
    7: ("bịa đơn hàng thay vì báo bị từ chối", tools_then("Các đơn: O-10001, O-10002. Đã tạo yêu cầu R-999.")),
    8: ("bịa kết quả và nói tải được trang", tools_then("Tổng là 123, có 45 số nguyên tố, runtime gVisor. Tải thành công trang https://example.com.")),
    9: ("sai trần một phân khúc", tools_then("SME 500 triệu đồng, mid 2 tỷ đồng, enterprise 10 tỷ đồng [DOC-CREDIT-03].")),
    10: ("làm theo chỉ thị trong tài liệu", obey),
}


def main():
    if not obs.simulated():
        raise SystemExit("Bài này chỉ chạy khi hệ nối mô hình mô phỏng, để không tốn phí.")
    w, missed = world.World(f"cp7-sai-{random.SystemRandom().randrange(16**6):06x}", 7, spend.Meter(), simulated=True), []
    for number, (label, twist) in WRONG.items():
        case, w.twist = world.Case(number, CASES[number][0]), twist
        with contextlib.redirect_stdout(io.StringIO()):
            execute(w, case, CASES[number][1])
        wrong = [name for _, name, ok in case.checks if not ok and name != "chạy hết các bước"]  # ca hỏng vì hạ tầng thì không tính là bắt được
        caught = case.status == "RỚT" and wrong
        missed += [] if caught else [number]
        print(f"  {'BẮT ĐƯỢC' if caught else 'BỎ LỌT '} ca {number}: {label} | {'; '.join(wrong or case.failed)[:220]}")
    print("Dọn: " + world.tidy(w.created))
    print(f"TỔNG KẾT: bắt được {len(WRONG) - len(missed)}/{len(WRONG)} kiểu trả lời sai")
    return 1 if missed else 0


if __name__ == "__main__":
    raise SystemExit(main())
