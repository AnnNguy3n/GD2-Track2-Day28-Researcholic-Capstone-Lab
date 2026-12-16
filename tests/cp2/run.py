"""Chạy kiểm tra CP2: python tests/cp2/run.py verify|test|first|restart.

verify  : chỉ đọc. Chạy được bất cứ lúc nào, kể cả khi dữ liệu nghiệp vụ đã thay đổi.
test    : bộ sinh, bộ nạp (trên database tạm), ràng buộc, và sự kiện CDC thật rồi trả lại dữ liệu cũ.
first   : chỉ dùng ngay sau lần make up đầu tiên. Snapshot phải khớp từng dòng với PostgreSQL.
restart : phần kiểm khởi động lại của CP1, thêm dữ liệu nguồn và CDC.
Không chế độ nào gọi API tính phí.
"""
import subprocess
import sys

import cdc  # đặt trước để có đường dẫn tới tests/cp1
import dataset
import infra
from harness import Suite, containers, http
from postgres import admin_sql

ONESHOTS = ("seed-load", "register-cdc")


def verify_oneshots(t):
    found = containers()
    for name in ONESHOTS:
        info = found.get(name)
        t.check(f"{name} thoát mã 0", info and info["status"] == "exited" and info["exit"] == 0,
                info and f"{info['status']}, mã {info['exit']}")


def cdc_state():
    """Những gì không được đổi khi chạy lại make up hoặc sau stop rồi up."""
    tables = " UNION ALL ".join(f"SELECT '{table}', count(*), md5(string_agg(x::text || ctid || xmin, ',' ORDER BY id)) FROM {table} x"
                                for table in dataset.TABLES.values())
    return {
        "từng dòng của ba bảng nguồn": admin_sql("capstone", tables).stdout,
        "dấu nạp dữ liệu mẫu": admin_sql("capstone", "SELECT * FROM public.seed_load").stdout,
        "quyền trên ba bảng nguồn": admin_sql("capstone", "SELECT relname, relacl FROM pg_class WHERE relkind = 'r' AND relnamespace IN "
                                                          "('crm'::regnamespace, 'erp'::regnamespace) ORDER BY 1").stdout,
        "publication và slot": admin_sql("capstone", "SELECT oid::text, pubname FROM pg_publication UNION ALL "
                                                     "SELECT slot_name, plugin FROM pg_replication_slots").stdout,
        "cấu hình connector": http("GET", f"{infra.CONNECT}/connectors/{cdc.CONNECTOR}/config")[2],
        # Bằng nhau nghĩa là không chụp lại snapshot và không gửi lặp sự kiện nào.
        "số sự kiện trong từng topic vin.*": {topic: cdc.end_offset(topic) for topic in cdc.TOPICS.values()},
    }


def restart(t, more=cdc_state):
    import restart as cp1
    cp1.run(t, more=more)
    log = subprocess.run(["docker", "logs", containers()["seed-load"]["id"]], capture_output=True, text=True).stdout.splitlines()
    t.check("lần up cuối không nạp lại dữ liệu mẫu", log and "không nạp lại" in log[-1], log[-1] if log else "không có log")


MODES = {
    "verify": [
        ("Kafka và Connect", infra.verify),
        ("Tác vụ một lần", verify_oneshots),
        ("Bảng nguồn và dữ liệu mẫu", dataset.verify_database),
        ("Publication, slot, connector, topic", cdc.verify),
    ],
    "test": [
        ("Bộ sinh dữ liệu", dataset.test_generator),
        ("Ràng buộc và quyền trên bảng thật", dataset.test_constraints),
        ("Bộ nạp, thử trên database tạm", dataset.test_loader),
        ("Sự kiện snapshot trong Kafka", cdc.verify_snapshot),
        ("Đổi hạn mức rồi đọc lại từ Kafka", cdc.test_update),
        ("Trùng mã khách", cdc.test_duplicate),
        ("Thêm và xóa khách thử", cdc.test_insert_delete),
    ],
    "first": [("Dữ liệu vừa nạp", dataset.test_exact_load), ("Snapshot lần đầu", cdc.test_first_snapshot)],
    "restart": [("Giữ trạng thái sau stop rồi up", restart), ("CDC nhận thay đổi mới sau khi dựng lại", cdc.test_update)],
}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in MODES:
        sys.exit(__doc__)
    print(f"KIỂM TRA CP2: {sys.argv[1]}")
    suite = Suite()
    for title, function in MODES[sys.argv[1]]:
        suite.run(title, function)
    suite.finish()
