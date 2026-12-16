"""Năm ca của CP3 theo guides/PHASES.md và các kiểm tra bổ sung. Mọi thay đổi đi qua PostgreSQL thật và DAG chạy theo lịch.

Bản ghi thử được chọn ngẫu nhiên từ dữ liệu đang có. Sau mỗi ca, dòng nguồn trở về đúng giá trị cũ.
"""
import random
import time
from datetime import datetime, timezone
from urllib.parse import quote

from cdc import TOPICS, transaction
from dataset import SEGMENT_CAP
from harness import wait_for
from postgres import admin_sql

import documents
from documents import run_dag, wait_run
from lakehouse import DAG, STEPS, TASKS, check_consistent, dag_runs, lake, lake_json, pipeline, publication, serving, task_states, wait_settled
from orchestrator import airflow

LIMIT_SECONDS = 120  # "trong khoảng một đến hai phút" của guides/PHASES.md
STEP_UNIT = 10**7


def clock(moment=None):
    return (moment or datetime.now(timezone.utc)).strftime("%H:%M:%S UTC")


def money(value):
    return f"{value:,}"


def started_at(run):
    return datetime.fromisoformat(run["start_date"])


def fact(key):
    """Dữ liệu một khách qua API, hoặc None khi API trả 404."""
    status, body = pipeline("GET", f"/facts/{key}")
    if status not in (200, 404):
        raise RuntimeError(f"/facts trả HTTP {status}")
    return body if status == 200 else None


def choose_customer():
    """Một khách active còn cách trần, nên có giá trị hợp lệ khác để đổi. Trả (id, phân khúc, hạn mức)."""
    rows = [line.split("|") for line in admin_sql("capstone", "SELECT id, segment, credit_vnd FROM crm.accounts WHERE status = 'active'").stdout.splitlines()]
    rows = [(key, segment, int(credit)) for key, segment, credit in rows if int(credit) + 2 * STEP_UNIT <= SEGMENT_CAP[segment]]
    return random.choice(rows)


class Restored:
    """Giữ nguyên dòng gốc của một bản ghi nguồn và trả lại khi ra khỏi khối with, kể cả updated_at."""

    def __init__(self, table, key, column):
        self.table, self.key, self.column = table, key, column

    def __enter__(self):
        line = admin_sql("capstone", f"SELECT {self.column}, updated_at, xmin FROM {self.table} WHERE id = '{self.key}'").stdout.strip()
        self.modified = False
        self.value, self.updated_at, self.version = line.split("|")
        return self

    def set(self, value):
        self.version, sent = transaction(
            f"UPDATE {self.table} SET {self.column} = '{value}', updated_at = now() "
            f"WHERE id = '{self.key}' AND xmin = '{self.version}'")
        self.modified = True
        return sent

    def __exit__(self, *_):
        if self.modified:
            transaction(f"UPDATE {self.table} SET {self.column} = '{self.value}', updated_at = '{self.updated_at}' "
                        f"WHERE id = '{self.key}' AND xmin = '{self.version}'")


def wait_fact(key, wanted, sent, seconds=LIMIT_SECONDS + 60):
    """Chờ tới khi API trả đúng điều kiện. Trả (dữ liệu, số giây kể từ lúc gửi lệnh SQL)."""
    found, _ = wait_for(lambda: (lambda row: (row,) if wanted(row) else None)(fact(key)), seconds, 1)
    if not found:
        raise RuntimeError(f"{key} chưa đổi trên API sau {seconds} giây. Lượt DAG gần nhất: {[(r['dag_run_id'], r['state']) for r in dag_runs(limit=3)]}")
    return found[0], time.monotonic() - sent


def describe(latest):
    return f"gold_version {latest['gold_version']}, silver {list(latest['silver_versions'].values())}, offset {list(latest['source_offsets'].values())}"


def stored_rows(key, latest):
    """Dòng của một khách trong Silver, Gold (đúng phiên bản đã công bố) và serving. None nếu không có."""
    silver = lake(f"SELECT * FROM s WHERE id = '{key}'", s=("silver/accounts", latest["silver_versions"]["silver/accounts"]))
    gold = lake(f"SELECT * FROM g WHERE account_id = '{key}'", g=("gold/account_facts", latest["gold_version"]))
    return {"silver": silver[0] if silver else None, "gold": gold[0] if gold else None, "serving": serving().get(key)}


def check_green_run(t, latest):
    run_id = latest["airflow_run_id"]
    states = task_states(run_id)
    t.check("lượt DAG theo lịch đã công bố, cả năm task success", run_id.startswith("scheduled__") and {k: v[0] for k, v in states.items()} == dict.fromkeys(TASKS, "success"),
            f"{run_id}, {({k: states[k][0] for k in TASKS if k in states})}")


def case_update(t):
    before = wait_settled()
    key, segment, _ = choose_customer()
    with Restored("crm.accounts", key, "credit_vnd") as row:
        old = int(row.value)
        new = old + STEP_UNIT
        print(f"       {clock()} trước khi sửa: {key} ({segment}) {money(old)} VND, {describe(before)}")
        sent = row.set(new)
        sent_at = datetime.now(timezone.utc)
        found, seconds = wait_fact(key, lambda r: r["credit_vnd"] == new, sent)
        t.check(f"GET /facts/{key} đổi đúng trong {LIMIT_SECONDS} giây", seconds <= LIMIT_SECONDS and fact(key)["credit_vnd"] == new,
                f"sửa {clock(sent_at)}, API thấy sau {seconds:.1f} giây, {money(old)} thành {money(found['credit_vnd'])}")
        after = wait_settled()
        t.check("gold_version tăng, manifest ghi đúng lần công bố", after["gold_version"] > before["gold_version"] and found["gold_version"] == after["gold_version"],
                f"{describe(before)} thành {describe(after)}")
        t.check("cdc_delay tính từ thay đổi thật ở nguồn", after["cdc_kind"] == "change" and 0 < after["cdc_delay_seconds"] <= LIMIT_SECONDS, f"{after['cdc_delay_seconds']} giây, công bố {after['published_at']}")
        rows = stored_rows(key, after)
        t.check("Silver, Gold và serving cùng có giá trị mới", {name: r and r["credit_vnd"] for name, r in rows.items()} == dict.fromkeys(rows, new))
        check_green_run(t, after)
        check_consistent(t, after)
    t.check("trả lại giá trị cũ, Gold công bố lại", wait_settled() and fact(key)["credit_vnd"] == old, f"{key} {money(old)} VND, gold_version {publication()['gold_version']}")


def case_contract(t):
    before, delta, served = wait_settled(), lake_tables(), serving()
    key, segment, _ = choose_customer()
    with Restored("crm.accounts", key, "credit_vnd") as row:
        old, bad = int(row.value), SEGMENT_CAP[segment] + 10**6
        sent_at = datetime.now(timezone.utc)
        sent = row.set(bad)
        print(f"       {clock(sent_at)} {key} ({segment}): {money(old)} thành {money(bad)} VND, trần {money(SEGMENT_CAP[segment])}")
        red, _ = wait_for(lambda: next((r for r in reversed(dag_runs(limit=5)) if r["state"] == "failed" and started_at(r) > sent_at), None), LIMIT_SECONDS + 60, 2)
        t.check(f"DAG theo lịch chuyển đỏ trong {LIMIT_SECONDS} giây", red and red["run_type"] == "scheduled" and time.monotonic() - sent <= LIMIT_SECONDS,
                red and f"{red['dag_run_id']}, sau {time.monotonic() - sent:.1f} giây")
        states = task_states(red["dag_run_id"])
        t.check("contract_check failed ngay lần đầu, không thử lại", states["contract_check"] == ("failed", 1), f"{states['contract_check'][0]}, lần thử {states['contract_check'][1]}")
        t.check("silver_to_gold và publish upstream_failed, không chạy lần nào", [states[k] for k in TASKS[3:]] == [("upstream_failed", 0)] * 2, {k: states[k][0] for k in TASKS})

        verdict = lake_json("manifests/business_contract.json")
        report = lake_json(verdict["report"])
        failed = {c["check"]: c["violations"] for c in report["checks"] if c["violations"]}
        t.check("báo cáo nêu đúng kiểm tra trần hạn mức, một dòng vi phạm", not verdict["ok"] and not report["ok"] and list(failed.values()) == [1] and "cap" in next(iter(failed)), f"lake/{verdict['report']}, {failed}")
        rows = lake_json(report["quarantine"])["rows"]
        t.check("quarantine chứa đúng dòng sai", [(r["row"]["id"], r["row"]["credit_vnd"]) for r in rows] == [(key, bad)], f"lake/{report['quarantine']}")
        events = pipeline("GET", "/lineage/events?limit=200")[1]["events"]
        event = next((e for e in events if e["eventType"] == "FAIL" and e["job"]["name"] == "business.contract"
                      and e["run"]["facets"]["airflow"]["airflowRunId"] == red["dag_run_id"]), None)
        t.check("lineage có sự kiện FAIL của đúng lượt DAG", event, event and f"lake/{event['path']}")
        # Chờ thêm một lượt để chắc dữ liệu sai không lọt qua ở lần chạy sau.
        again, _ = wait_for(lambda: next((r for r in dag_runs(limit=5) if r["state"] == "failed" and started_at(r) > started_at(red)), None), 120, 2)
        t.check("lượt kế tiếp vẫn đỏ khi nguồn chưa sửa", again, again and again["dag_run_id"])
        now = lake_tables()
        t.check("bảng Gold, manifest, serving và API giữ nguyên", {k: now[k] for k in now if k.startswith("gold/")} == {k: delta[k] for k in delta if k.startswith("gold/")}
                and lake_json("manifests/latest.json") == before and serving() == served and fact(key)["credit_vnd"] == old, describe(before))

        fixed = old + 2 * STEP_UNIT  # khác cả giá trị ban đầu, để thấy rõ Gold được công bố lại
        sent = row.set(fixed)
        _, seconds = wait_fact(key, lambda r: r["credit_vnd"] == fixed, sent)
        after = wait_settled()
        t.check("sửa ở nguồn: DAG xanh và Gold công bố lại", after["gold_version"] > before["gold_version"] and lake_json("manifests/business_contract.json")["ok"],
                f"{money(bad)} thành {money(fixed)} VND sau {seconds:.1f} giây, gold_version {before['gold_version']} thành {after['gold_version']}")
        check_green_run(t, after)
        check_consistent(t, after, "sau khi sửa: ")
    t.check("trả lại giá trị cũ", wait_settled() and fact(key)["credit_vnd"] == old, f"{key} {money(old)} VND")


def case_delete(t):
    """Khách thử mới thêm nên không có đơn hàng hay yêu cầu nào tham chiếu, và cũng là ca khách không có đơn."""
    before = wait_settled()
    key = f"C-{random.randrange(900_000_000, 1_000_000_000)}"
    insert_xid, sent = transaction("INSERT INTO crm.accounts (id, display_name, region, segment, status, credit_vnd) "
                          f"VALUES ('{key}', 'Công ty thử Lakehouse', 'Tây Nguyên', 'sme', 'active', 50000000)")
    present = True
    try:
        found, seconds = wait_fact(key, bool, sent)
        added = wait_settled()
        rows = stored_rows(key, added)
        t.check("khách mới có ở Silver, Gold, serving và API", all(rows.values()), f"{key} sau {seconds:.1f} giây, gold_version {added['gold_version']}")
        t.check("khách không có đơn vẫn có dòng Gold, các tổng bằng 0", [found[c] for c in ("confirmed_orders", "confirmed_total_vnd", "open_credit_requests")] == [0, 0, 0])
        _, sent = transaction(f"DELETE FROM crm.accounts WHERE id = '{key}' AND xmin = '{insert_xid}'")
        present = False
        _, seconds = wait_fact(key, lambda r: r is None, sent)
        after = wait_settled()
        t.check("xóa ở nguồn: API trả 404", seconds <= LIMIT_SECONDS and fact(key) is None, f"sau {seconds:.1f} giây")
        rows = stored_rows(key, after)
        t.check("biến mất khỏi Silver, Gold và serving", not any(rows.values()), f"gold_version {added['gold_version']} thành {after['gold_version']}")
        ops = [(r["op"], r["offset_id"]) for r in lake(f"SELECT op, offset_id FROM b WHERE key_id = '{key}' ORDER BY offset_id", b="bronze/cdc")]
        processed = next(x for x in pipeline("GET", "/tables")[1]["tables"] if x["name"] == "bronze/cdc")["processed_offsets"][TOPICS["accounts"]]
        t.check("Bronze giữ lịch sử c rồi d, tombstone ngay sau d đã được đọc qua", [op for op, _ in ops] == ["c", "d"] and processed >= ops[-1][1] + 1, f"{ops}, đã xử lý tới offset {processed}")
        count = lambda latest: latest["tables"]["gold/account_facts"]["rows"]  # noqa: E731
        t.check("số khách trên Gold trở về như trước", count(before) == count(after) == count(added) - 1, f"{count(before)}, {count(added)}, {count(after)}")
        check_consistent(t, after)
    finally:
        if present:
            transaction(f"DELETE FROM crm.accounts WHERE id = '{key}' AND xmin = '{insert_xid}'")


def lake_tables():
    return {row["name"]: (row["version"], row["rows"]) for row in pipeline("GET", "/tables")[1]["tables"]}


def bronze_state():
    return lake("SELECT count(*) AS rows, count(DISTINCT (topic, offset_id)) AS keys, md5(string_agg(topic || offset_id || op || key_id, ',' ORDER BY topic, offset_id)) AS digest FROM b", b="bronze/cdc")[0]


def call_step(step, run_id):
    """Gọi thẳng một bước. 503 nghĩa là lượt theo lịch đang giữ khóa, chờ rồi gọi lại."""
    answer, _ = wait_for(lambda: (lambda r: r if r[0] != 503 else None)(pipeline("POST", f"/steps/{step}", {"airflow_run_id": run_id})), 60, 2)
    if not answer:
        raise RuntimeError(f"bước {step} bận quá 60 giây")
    return answer


def case_replay(t):
    latest = wait_settled()
    tables, rows = lake_tables(), bronze_state()
    for number in (1, 2):
        run_id, state, tasks = run_dag(DAG)
        t.check(f"chạy lại lần {number}: Bronze success, bốn task sau skipped", state == "success" and tasks == dict.fromkeys(TASKS, "skipped") | {TASKS[0]: "success"}, f"{run_id}, {({k: tasks[k] for k in TASKS})}")
        status, body = call_step("bronze", run_id)
        t.check(f"chạy lại lần {number}: changed=false, không thêm dòng", status == 200 and (body["changed"], body["pending"], body["rows"]) == (False, False, 0), body)
    t.check("Bronze giữ nguyên số dòng và tập khóa (topic, offset)", bronze_state() == rows and rows["rows"] == rows["keys"], f"{rows['rows']} dòng, {rows['keys']} khóa")
    t.check("phiên bản mọi bảng và lần công bố giữ nguyên", lake_tables() == tables and publication() == latest, describe(latest))

    run_id = latest["airflow_run_id"]
    status, _ = airflow("POST", f"/dags/{DAG}/clearTaskInstances", {"dry_run": False, "dag_run_id": run_id, "only_failed": False, "only_running": False, "reset_dag_runs": True})
    if status != 200:
        raise RuntimeError(f"không chạy lại được {run_id}: HTTP {status}")
    _, state, tasks = wait_run(run_id, DAG)
    t.check("xóa trạng thái rồi chạy lại chính lượt đã công bố", state == "success" and tasks[TASKS[0]] == "success" and bronze_state() == rows and publication() == latest, f"{run_id}, {({k: tasks[k] for k in TASKS})}")
    answers = {step: call_step(step, run_id) for step in STEPS}
    t.check("gọi lại đủ năm bước cùng lượt: đều changed=false", all(status == 200 and body["changed"] is False for status, body in answers.values()) and lake_tables() == tables and publication() == latest)


def case_search(t):
    documents.verify(t)
    documents.changes(t)


def extra_erp(t):
    """Đơn draft thành confirmed và yêu cầu submitted thành approved, trên hai khách chọn ngẫu nhiên."""
    wait_settled()
    pick = lambda sql: random.choice([line.split("|") for line in admin_sql("capstone", sql).stdout.splitlines()])  # noqa: E731
    order, buyer, amount = pick("SELECT id, account_id, amount_vnd FROM erp.orders WHERE status = 'draft'")
    request, asker = pick("SELECT id, account_id FROM erp.credit_requests WHERE status = 'submitted'")
    start = {key: fact(key) for key in (buyer, asker)}
    with Restored("erp.orders", order, "status") as first, Restored("erp.credit_requests", request, "status") as second:
        sent = first.set("confirmed")
        second.set("approved")
        found, seconds = wait_fact(buyer, lambda r: r["confirmed_orders"] == start[buyer]["confirmed_orders"] + 1, sent)
        t.check("đơn draft thành confirmed: Gold tăng đúng một đơn và đúng số tiền", found["confirmed_total_vnd"] == start[buyer]["confirmed_total_vnd"] + int(amount), f"{buyer}, {order}, +{money(int(amount))} VND sau {seconds:.1f} giây")
        found, _ = wait_fact(asker, lambda r: r["open_credit_requests"] == start[asker]["open_credit_requests"] - 1, sent)
        t.check("yêu cầu được duyệt không còn tính là đang mở", True, f"{asker}, {request}, {start[asker]['open_credit_requests']} thành {found['open_credit_requests']}")
        check_consistent(t, wait_settled())
    wait_settled()
    figures = lambda row: {k: v for k, v in row.items() if k not in ("gold_version", "published_at")}  # noqa: E731
    t.check("trả lại hai bản ghi ERP, số liệu trở về như cũ", all(figures(fact(key)) == figures(start[key]) for key in start))


BUSINESS = [
    ("Ca 1. Sửa khách hợp lệ", case_update),
    ("Ca 2. Vượt trần phân khúc rồi khôi phục", case_contract),
    ("Ca 3. Xóa khách ở nguồn", case_delete),
    ("Ca 4. Chạy lại Bronze khi không có sự kiện mới", case_replay),
]
DOCUMENTS = [(f'Ca 5. Tìm kiếm "{documents.QUESTION}"', case_search)]
EXTRA = [("Bổ sung. Thay đổi đơn hàng và yêu cầu hạn mức", extra_erp)]
