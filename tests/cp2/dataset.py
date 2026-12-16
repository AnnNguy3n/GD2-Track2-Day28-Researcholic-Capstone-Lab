"""Phần Hưng: bộ sinh dữ liệu, bảng nguồn và bước nạp.

Chạy riêng: python tests/cp2/dataset.py [generator|database|constraints|loader]   (generator không cần dịch vụ nào đang chạy)
"""
import csv
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "cp1"), str(ROOT / "data")]
import generate  # noqa: E402

SEGMENT_CAP = {"sme": 400_000_000, "mid": 2_000_000_000, "enterprise": 10_000_000_000}  # chép từ DATA-SPEC, không lấy của generator
REGIONS = {"Đông Bắc Bộ", "Tây Bắc Bộ", "Đồng bằng sông Hồng", "Bắc Trung Bộ", "Duyên hải Nam Trung Bộ", "Tây Nguyên",
           "Đông Nam Bộ", "Đồng bằng sông Cửu Long"}
TABLES = {"accounts": "crm.accounts", "orders": "erp.orders", "credit_requests": "erp.credit_requests"}
MINIMUM = {"accounts": 200, "orders": 2000, "credit_requests": 300}


def normalize(row):
    """Đưa một dòng từ CSV, SQL hoặc sự kiện Kafka về cùng kiểu để so sánh trực tiếp."""
    return {k: datetime.fromisoformat(v).timestamp() if k == "updated_at" else int(v) if k.endswith("_vnd") else v for k, v in row.items()}


def parse(files):
    return {name: [normalize(row) for row in csv.DictReader(io.StringIO(files[f"{name}.csv"].decode("utf-8")))] for name in TABLES}


def dataset(seed):
    """{tên bảng: {id: dòng}} của một seed, dùng làm đáp án khi kiểm snapshot."""
    return {name: {row["id"]: row for row in rows} for name, rows in parse(generate.build(seed)).items()}


def database_rows(name, database="capstone"):
    from postgres import admin_sql
    result = admin_sql(database, f"SELECT row_to_json(x) FROM {TABLES[name]} x")
    if result.returncode:
        raise RuntimeError(result.stderr.strip()[:300])
    return {row["id"]: row for row in (normalize(json.loads(line)) for line in result.stdout.splitlines())}


def loaded_seed(database="capstone"):
    from postgres import admin_sql
    text = admin_sql(database, "SELECT seed FROM public.seed_load").stdout.strip()
    return int(text) if text else None


def check_rules(t, label, tables):
    """Quy tắc trong DATA-SPEC, áp lên dữ liệu của bất kỳ seed nào."""
    accounts = {row["id"]: row for row in tables["accounts"]}
    counts = {name: len(rows) for name, rows in tables.items()}
    t.check(f"{label}: đủ quy mô tối thiểu", all(counts[n] >= MINIMUM[n] for n in MINIMUM), counts)
    for name, prefix in (("accounts", "C-"), ("orders", "O-"), ("credit_requests", "R-")):
        ids = [row["id"] for row in tables[name]]
        ok = len(set(ids)) == len(ids) and all(i.startswith(prefix) and i[2:].isdigit() for i in ids)
        t.check(f"{label}: id {prefix}<số> không trùng", ok, f"{ids[0]} đến {ids[-1]}")
    regions = Counter(a["region"] for a in accounts.values())
    t.check(f"{label}: đủ 8 vùng", set(regions) == REGIONS, dict(regions.most_common()))
    names = [a["display_name"] for a in accounts.values()]
    t.check(f"{label}: tên công ty không trùng, không rỗng", len(set(names)) == len(names) and all(n.startswith("Công ty ") for n in names))
    for name, column, allowed in (("accounts", "segment", set(SEGMENT_CAP)), ("accounts", "status", {"active", "paused", "pending"}),
                                  ("orders", "status", {"draft", "confirmed", "paid"}),
                                  ("credit_requests", "status", {"submitted", "approved", "rejected"})):
        found = Counter(row[column] for row in tables[name])
        t.check(f"{label}: {name}.{column} đủ và đúng giá trị", set(found) == allowed, dict(found))
    over = [a["id"] for a in accounts.values() if not 0 <= a["credit_vnd"] <= SEGMENT_CAP[a["segment"]]]
    t.check(f"{label}: hạn mức không vượt trần phân khúc", not over, f"{len(over)} vi phạm")
    over = [r["id"] for r in tables["credit_requests"] if not 0 < r["requested_vnd"] <= SEGMENT_CAP[accounts[r["account_id"]]["segment"]]]
    t.check(f"{label}: mức đề nghị không vượt trần phân khúc", not over, f"{len(over)} vi phạm")
    amounts = [row[c] for name, c in (("accounts", "credit_vnd"), ("orders", "amount_vnd"), ("credit_requests", "requested_vnd")) for row in tables[name]]
    t.check(f"{label}: mọi số tiền là bội của 1 triệu", all(a > 0 and a % 1_000_000 == 0 for a in amounts),
            f"từ {min(amounts) // 10**6} đến {max(amounts) // 10**6} triệu")
    orphans = [row["id"] for name in ("orders", "credit_requests") for row in tables[name] if row["account_id"] not in accounts]
    t.check(f"{label}: khóa ngoại đều tồn tại", not orphans, f"{len(orphans)} mồ côi")
    keys = [r["idempotency_key"] for r in tables["credit_requests"]]
    t.check(f"{label}: idempotency_key duy nhất, dài 8 đến 80 ký tự", len(set(keys)) == len(keys) and all(8 <= len(k) <= 80 for k in keys))


def generate_in_new_process(seed, out, hash_seed):
    """Tiến trình riêng, PYTHONHASHSEED và múi giờ khác nhau, để lộ phụ thuộc ngầm nếu có."""
    env = {**os.environ, "PYTHONHASHSEED": hash_seed, "TZ": "UTC" if hash_seed == "1" else "Asia/Tokyo", "PYTHONDONTWRITEBYTECODE": "1"}
    command = [sys.executable, str(ROOT / "data" / "generate.py"), "--seed", str(seed), "--out", str(out)]
    subprocess.run(command, check=True, capture_output=True, env=env)
    return {path.name: path.read_bytes() for path in sorted(Path(out).iterdir())}


def test_generator(t):
    seed, other = generate.DEFAULT_SEED, 20261216
    with tempfile.TemporaryDirectory() as folder:
        first = generate_in_new_process(seed, f"{folder}/1", "1")
        second = generate_in_new_process(seed, f"{folder}/2", "2")
        changed = generate_in_new_process(other, f"{folder}/3", "1")
    t.check("hai lần chạy sinh cùng danh sách tệp", list(first) == list(second), ", ".join(first))
    for name in first:
        digests = [hashlib.sha256(files[name]).hexdigest() for files in (first, second)]
        t.check(f"seed {seed}: {name} giống nhau từng byte", first[name] == second[name] and digests[0] == digests[1],
                f"{len(first[name])} byte, sha256 {digests[0]}")
    for name in TABLES:
        t.check(f"seed {other}: {name}.csv khác seed {seed}", changed[f"{name}.csv"] != first[f"{name}.csv"],
                f"sha256 {hashlib.sha256(changed[f'{name}.csv']).hexdigest()}")
    check_rules(t, f"seed {seed}", parse(first))
    check_rules(t, f"seed {other}", parse(changed))


def verify_database(t):
    """Chỉ đọc. Đúng cả khi dữ liệu nghiệp vụ đã thay đổi sau lần nạp."""
    from postgres import admin_sql
    columns = admin_sql("capstone", """
        SELECT table_schema || '.' || table_name || ':' || string_agg(column_name || ' ' || data_type || CASE is_nullable WHEN 'NO' THEN '' ELSE ' NULL' END, ',' ORDER BY ordinal_position)
        FROM information_schema.columns WHERE table_schema IN ('crm', 'erp') GROUP BY table_schema, table_name ORDER BY 1""").stdout.splitlines()
    time = "updated_at timestamp with time zone"
    t.check("cột và kiểu dữ liệu đúng DATA-SPEC", columns == [
        f"crm.accounts:id text,display_name text,region text,segment text,status text,credit_vnd bigint,{time}",
        f"erp.credit_requests:id text,account_id text,requested_vnd bigint,reason text,status text,idempotency_key text,{time}",
        f"erp.orders:id text,account_id text,amount_vnd bigint,status text,{time}"], f"{len(columns)} bảng")
    constraints = Counter(admin_sql("capstone", "SELECT conrelid::regclass::text || ':' || contype::text FROM pg_constraint "
                                                "WHERE connamespace IN ('crm'::regnamespace, 'erp'::regnamespace)").stdout.split())
    t.check("đủ khóa chính, khóa ngoại, CHECK, UNIQUE", constraints == {
        "crm.accounts:p": 1, "crm.accounts:c": 3, "erp.orders:p": 1, "erp.orders:f": 1, "erp.orders:c": 2,
        "erp.credit_requests:p": 1, "erp.credit_requests:f": 1, "erp.credit_requests:c": 2, "erp.credit_requests:u": 1}, dict(constraints))
    seed = loaded_seed()
    t.check("có dấu nạp dữ liệu mẫu", seed is not None, f"seed {seed}")
    marker = admin_sql("capstone", "SELECT accounts, orders, requests FROM public.seed_load").stdout.strip()
    t.check("lần nạp đủ số dòng của bộ sinh", marker == "|".join(str(len(rows)) for rows in dataset(seed).values()), marker)
    for name in TABLES:
        rows = len(database_rows(name))
        t.check(f"{TABLES[name]} có dữ liệu", rows > 0, f"{rows} dòng hiện tại")


def test_exact_load(t):
    """Chỉ dùng trên hệ vừa dựng, trước mọi thay đổi: từng dòng trong database phải bằng đúng bộ sinh."""
    expected = dataset(loaded_seed())
    for name in TABLES:
        actual = database_rows(name)
        t.check(f"{TABLES[name]} khớp từng giá trị với bộ sinh", actual == expected[name], f"{len(actual)} dòng")


def test_constraints(t):
    """Mọi lệnh ghi đều ROLLBACK nên không sinh sự kiện CDC."""
    from postgres import admin_sql, role_sql
    account = admin_sql("capstone", "SELECT id FROM crm.accounts WHERE segment = 'sme' ORDER BY id LIMIT 1").stdout.strip()
    request = "INSERT INTO erp.credit_requests (id, account_id, requested_vnd, reason, status, idempotency_key) VALUES ('R-{}', '{}', {}, 'thử ràng buộc', '{}', '{}')"
    good = request.format(900000001, account, 1_000_000, "submitted", "cp2-probe-key")
    cases = [
        ("cho phép hạn mức vượt trần để CP3 kiểm contract", None, f"UPDATE crm.accounts SET credit_vnd = 5000000000 WHERE id = '{account}'"),
        ("chặn hạn mức âm", "check constraint", f"UPDATE crm.accounts SET credit_vnd = -1 WHERE id = '{account}'"),
        ("chặn phân khúc lạ", "check constraint", f"UPDATE crm.accounts SET segment = 'vip' WHERE id = '{account}'"),
        ("chặn đơn của khách không tồn tại", "foreign key", "INSERT INTO erp.orders VALUES ('O-900000001', 'C-0', 1, 'draft', now())"),
        ("chặn mức đề nghị bằng 0", "check constraint", request.format(900000001, account, 0, "submitted", "cp2-probe-key")),
        ("chặn trạng thái yêu cầu lạ", "check constraint", request.format(900000001, account, 1, "done", "cp2-probe-key")),
        ("chặn trùng idempotency_key", "unique constraint", good + "; " + request.format(900000002, account, 1, "submitted", "cp2-probe-key")),
    ]
    for label, error, sql in cases:
        result = admin_sql("capstone", f"BEGIN; {sql}; ROLLBACK;")
        ok = result.returncode == 0 if error is None else error in result.stderr
        t.check(label, ok, result.stderr.strip()[:110])
    result = role_sql("agent_app", "capstone", f"BEGIN; {good}; ROLLBACK;")
    t.check("agent_app INSERT được erp.credit_requests thật (đã hoàn tác)", result.returncode == 0, result.stderr.strip()[:110])
    for role in ("cdc", "agent_app"):
        result = role_sql(role, "capstone", "SELECT " + " + ".join(f"(SELECT count(*) FROM {table})" for table in TABLES.values()))
        t.check(f"{role} đọc được cả ba bảng thật", result.returncode == 0, result.stdout.strip() + " dòng")


def run_loader(database, folder, seed=""):
    """Chạy đúng data/load.sh trong image Postgres, nhưng trỏ vào database tạm."""
    from common import compose, redact
    result = compose("run", "--rm", "--no-deps", "-T", "-e", f"PGDATABASE={database}", "-e", f"DATA_SEED={seed}",
                     "-v", f"{ROOT / 'data'}:/seed:ro", "-v", f"{folder}:/seed-data:ro",
                     "--entrypoint", "bash", "postgres-init", "/seed/load.sh", capture_output=True, stdin=subprocess.DEVNULL)
    message = [line for line in (result.stdout + result.stderr).splitlines() if "seed-load" in line or "ERROR" in line]
    return result.returncode, redact(" ".join(message))


def test_loader(t):
    """Thử mọi nhánh của bước nạp trên database tạm, không đụng tới capstone."""
    from harness import unique
    from postgres import SQL_DIR, admin_sql
    probe = unique("cp2_probe").replace("-", "_")
    count = lambda: admin_sql(probe, "SELECT (SELECT count(*) FROM crm.accounts), (SELECT count(*) FROM erp.orders), "  # noqa: E731
                                     "(SELECT count(*) FROM erp.credit_requests), (SELECT count(*) FROM public.seed_load)").stdout.strip()
    with tempfile.TemporaryDirectory(dir=work_dir()) as folder:
        folder = Path(folder)
        for seed in (99, 100):
            generate.write(seed, folder / str(seed))
        try:
            admin_sql("postgres", f"CREATE DATABASE {probe}")
            for name in ("30-capstone.sql", "35-source-tables.sql", "40-credit-requests.sql", "35-source-tables.sql"):
                step = admin_sql(probe, (SQL_DIR / name).read_text(encoding="utf-8"))
                if step.returncode:
                    raise RuntimeError(f"{name}: {step.stderr.strip()[:200]}")

            broken = folder / "hong"
            files = generate.write(99, broken)
            (broken / "orders.csv").write_bytes(files["orders.csv"].replace(b",paid,", b",paix,", 1))
            code, message = run_loader(probe, broken)
            t.check("tệp sai checksum: từ chối, không ghi dòng nào", code != 0 and count() == "0|0|0|0", message)
            sums = "".join(f"{hashlib.sha256((broken / n).read_bytes()).hexdigest()}  {n}\n" for n in sorted(files) if n != "SHA256SUMS")
            (broken / "SHA256SUMS").write_text(sums)
            code, message = run_loader(probe, broken)
            t.check("lỗi giữa chừng: hủy cả transaction", code != 0 and "check constraint" in message and count() == "0|0|0|0", message[-200:])

            code, message = run_loader(probe, folder / "99", "99")
            t.check("nạp seed 99 vào database trống", code == 0 and count() == "200|2000|300|1", message)
            expected = dataset(99)
            t.check("dữ liệu seed 99 khớp từng giá trị", all(database_rows(n, probe) == expected[n] for n in TABLES))

            admin_sql(probe, "UPDATE crm.accounts SET credit_vnd = 7000000 WHERE id = 'C-1001'; DELETE FROM erp.orders WHERE id = 'O-10001'")
            # ctid và xmin đổi mỗi khi dòng bị ghi lại, nên không đổi nghĩa là Debezium cũng không thấy gì mới.
            state = lambda: "".join(admin_sql(probe, f"SELECT id, ctid, xmin, x FROM {table} x ORDER BY id").stdout  # noqa: E731
                                    for table in TABLES.values())
            before = state()
            for label, data, seed in (("cùng seed", "99", "99"), ("seed có số 0 ở đầu", "99", "0099"), ("không chỉ định seed", "100", "")):
                code, message = run_loader(probe, folder / data, seed)
                t.check(f"nạp lại, {label}: giữ nguyên dòng đã sửa và đã xóa", code == 0 and before and before == state(), message)
            code, message = run_loader(probe, folder / "100", "100")
            t.check("nạp seed khác lên dữ liệu đã có: báo lỗi, không đổi gì", code != 0 and before == state(), message)

            admin_sql(probe, "DELETE FROM public.seed_load")
            code, message = run_loader(probe, folder / "99", "99")
            t.check("dữ liệu có sẵn nhưng thiếu dấu nạp: báo lỗi kèm số dòng", code != 0 and "200 1999 300" in message, message)
        finally:
            admin_sql("postgres", f"DROP DATABASE IF EXISTS {probe} WITH (FORCE)")


def work_dir():
    """Docker Desktop chỉ mount được thư mục được chia sẻ, nên tệp tạm đặt trong .work của repo (đã gitignore)."""
    path = ROOT / ".work"
    path.mkdir(exist_ok=True)
    return path


GROUPS = {"generator": test_generator, "database": verify_database, "constraints": test_constraints, "loader": test_loader}

if __name__ == "__main__":
    names = sys.argv[1:] or list(GROUPS)
    if set(names) - set(GROUPS):
        sys.exit(__doc__)
    from harness import Suite
    suite = Suite()
    for name in names:
        suite.run(name, GROUPS[name])
    suite.finish()
