"""Chạy kiểm tra CP1: python tests/cp1/run.py verify|test|restart.

verify  : chỉ đọc trạng thái, không gọi API tính phí.
test    : tích hợp có ghi dữ liệu tạm rồi tự dọn, gọi LLM đúng một lần (SKIP_CHAT=1 để bỏ).
restart : ghi dữ liệu đánh dấu, make stop, make up, rồi kiểm tra mọi thứ còn nguyên.
Đây là test của riêng CP1. Bộ 10 case trong tests/ACCEPTANCE.md sẽ thay nội dung `make test` ở CP7.
"""
import sys

from harness import Suite

import gateway
import platform_core
import postgres
import restart

MODES = {
    "verify": [
        ("Container, mạng, cổng, RAM", platform_core.verify_containers),
        ("Postgres", postgres.verify),
        ("MinIO và Qdrant", platform_core.verify_storage),
        ("LiteLLM và embedding", gateway.verify),
    ],
    "test": [
        ("Quyền Postgres, thử bằng role thật", postgres.test_privileges),
        ("MinIO đọc ghi", platform_core.test_minio),
        ("Qdrant đọc ghi", platform_core.test_qdrant),
        ("Cô lập mạng", platform_core.test_isolation),
        ("Embedding qua LiteLLM", gateway.test_embeddings),
        ("Virtual key và ngân sách", gateway.test_budget),
        ("Chat qua alias llm", gateway.test_chat),
        ("Metrics", gateway.test_metrics),
    ],
    "restart": [("Giữ trạng thái sau stop rồi up", restart.run)],
}

if len(sys.argv) != 2 or sys.argv[1] not in MODES:
    sys.exit(__doc__)
print(f"KIỂM TRA CP1: {sys.argv[1]}" + (" (chưa phải 10 case chấp nhận của CP7)" if sys.argv[1] == "test" else ""))
suite = Suite()
for title, function in MODES[sys.argv[1]]:
    suite.run(title, function)
suite.finish()
