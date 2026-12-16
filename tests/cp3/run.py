"""Chạy kiểm tra CP3: python tests/cp3/run.py verify|test|restart|recovery.

verify   : không sửa dữ liệu. Chờ pipeline xử lý hết sự kiện rồi đối chiếu nguồn, Silver, Gold, serving, Qdrant.
test     : unit test, năm ca của CP3 và kiểm tra bổ sung, đi qua DAG thật. Mất khoảng 10 đến 15 phút.
restart  : kiểm tra khởi động lại của CP1 và CP2, thêm lake, Gold, serving và chỉ mục tài liệu.
recovery : diễn tập lỗi giữa chừng, có dừng dịch vụ trong lúc chạy.
Không chế độ nào gọi API tính phí. Phần tài liệu được bỏ qua khi không bật profile agents.
"""
import importlib.util
import sys
from pathlib import Path

import lakehouse  # đặt trước để có đường dẫn tới tests/cp1 và tests/cp2
import documents
import orchestrator
import cases
import recovery
from harness import Suite
from common import PROFILES

# tests/cp2 cũng có run.py, nên nạp theo đường dẫn.
spec = importlib.util.spec_from_file_location("cp2_run", Path(__file__).resolve().parents[1] / "cp2" / "run.py")
cp2 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cp2)


def with_documents(groups):
    if "agents" in PROFILES:
        return groups
    return [(title, lambda t, title=title: t.skip(title, "không bật profile agents")) for title, _ in groups]


def state():
    """Những gì không được đổi sau khi dừng và dựng lại, khi nguồn không có thay đổi mới."""
    latest = lakehouse.wait_settled()
    kept = {
        "lần công bố Gold": latest,
        "phiên bản và số dòng mọi bảng Delta": cases.lake_tables(),
        "từng khóa (topic, offset) trong Bronze": cases.bronze_state(),
        "serving.account_features": lakehouse.serving(),
    }
    return cp2.cdc_state() | kept | ({"điểm trong collection docs": documents.points()} if "agents" in PROFILES else {})


def restart(t):
    cp2.restart(t, more=state)


MODES = {
    "verify": [("Airflow và tài khoản lake", orchestrator.verify), ("Pipeline nghiệp vụ", lakehouse.verify), *with_documents([("Tài liệu và tìm kiếm", documents.verify)])],
    "test": [("Unit test của pipeline", lakehouse.unit), *cases.BUSINESS, *with_documents(cases.DOCUMENTS), *cases.EXTRA],
    "restart": [("Giữ trạng thái sau stop rồi up", restart), ("CDC nhận thay đổi mới sau khi dựng lại", cp2.cdc.test_update),
                ("Pipeline nhận thay đổi mới sau khi dựng lại", cases.case_update)],
    "recovery": recovery.GROUPS,
}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in MODES:
        sys.exit(__doc__)
    print(f"KIỂM TRA CP3: {sys.argv[1]}")
    suite = Suite()
    for title, function in MODES[sys.argv[1]]:
        suite.run(title, function)
    suite.finish()
