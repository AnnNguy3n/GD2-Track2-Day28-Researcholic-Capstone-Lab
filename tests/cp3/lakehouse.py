"""Phần Hưng: pipeline nghiệp vụ, Delta, contract, lineage và API.

Chạy riêng: python tests/cp3/lakehouse.py unit|verify   (cần profile core và data)
  unit   : test của services/pipeline trong một container tạm, dùng kho lake trên đĩa, không đụng hệ đang chạy.
  verify : chỉ đọc. Silver, Gold, serving và API phải khớp PostgreSQL, sau khi chờ pipeline xử lý hết sự kiện.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "cp2"), str(ROOT / "tests" / "cp1")]
from harness import SECRETS, Suite, containers, docker_exec, http, wait_for  # noqa: E402
from platform_core import GIB, verify_usage  # noqa: E402
from postgres import admin_sql, role_sql  # noqa: E402

from cdc import TOPICS, end_offset  # noqa: E402
from dataset import TABLES, database_rows, normalize  # noqa: E402
from orchestrator import airflow  # noqa: E402

PIPELINE = "http://127.0.0.1:28116"
DAG = "business_lakehouse"
TASKS = ("cdc_to_bronze", "bronze_to_silver", "contract_check", "silver_to_gold", "publish")
STEPS = ("bronze", "silver", "contract", "gold", "publish")
SETTLE_SECONDS = 180
# Viết độc lập với SQL của pipeline: đếm bằng truy vấn con cho từng khách, không JOIN.
FACTS_SQL = """
    SELECT a.id, a.display_name, a.region, a.segment, a.status, a.credit_vnd,
           (SELECT count(*) FROM {orders} o WHERE o.account_id = a.id AND o.status = 'confirmed'),
           (SELECT coalesce(sum(amount_vnd), 0) FROM {orders} o WHERE o.account_id = a.id AND o.status = 'confirmed'),
           (SELECT count(*) FROM {credit_requests} r WHERE r.account_id = a.id AND r.status = 'submitted')
    FROM {accounts} a ORDER BY a.id"""
FACTS_COLUMNS = ("account_id", "display_name", "region", "segment", "status", "credit_vnd", "confirmed_orders", "confirmed_total_vnd", "open_credit_requests")


def pipeline(method, path, body=None, token=None, timeout=90):
    """Gọi API pipeline. Trả (mã HTTP, JSON hoặc chuỗi)."""
    headers = {"Authorization": f"Bearer {SECRETS['PIPELINE_TOKEN'] if token is None else token}"} if token != "" else {}
    status, _, text = http(method, PIPELINE + path, body, headers, timeout)
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


def publication():
    status, body = pipeline("GET", "/publication")
    return body if status == 200 else None


def lake(sql, **tables):
    """Đọc thẳng Delta trong MinIO rồi chạy SQL, không qua API. tables: tên view -> đường dẫn hoặc (đường dẫn, phiên bản)."""
    script = """
import json, os, sys, duckdb
from deltalake import DeltaTable
request = json.load(sys.stdin)
options = {"AWS_ENDPOINT_URL": "http://minio:9000", "AWS_ACCESS_KEY_ID": os.environ["LAKE_ACCESS_KEY"],
           "AWS_SECRET_ACCESS_KEY": os.environ["LAKE_SECRET_KEY"], "AWS_REGION": "us-east-1", "AWS_ALLOW_HTTP": "true"}
connection = duckdb.connect()
connection.execute("SET TimeZone = 'UTC'")
for name, (path, version) in request["tables"].items():
    connection.register(name, DeltaTable(f"s3://lake/{path}", version=version, storage_options=options).to_pyarrow_table(engine="datafusion"))
result = connection.sql(request["sql"])
print(json.dumps([dict(zip(result.columns, row)) for row in result.fetchall()], default=str, ensure_ascii=False))
"""
    tables = {name: (value, None) if isinstance(value, str) else value for name, value in tables.items()}
    result = docker_exec("pipeline", "python", "-c", script, stdin=json.dumps({"sql": sql, "tables": tables}))
    if result.returncode:
        raise RuntimeError(f"không đọc được lake: {result.stderr.strip()[-300:]}")
    return json.loads(result.stdout)


def lake_json(path):
    """Đọc một tệp JSON trong bucket lake bằng mc, không qua pipeline. None nếu không có."""
    from platform_core import mc
    result = mc(f"mc cat 'local/lake/{path}'")
    return json.loads(result.stdout) if result.returncode == 0 else None


def serving():
    """{account_id: dòng} của serving.account_features."""
    rows = admin_sql("capstone", "SELECT row_to_json(f) FROM serving.account_features f").stdout.splitlines()
    return {row["account_id"]: row for row in map(json.loads, rows)}


def dag_runs(dag=DAG, limit=20):
    return airflow("GET", f"/dags/{dag}/dagRuns?order_by=-start_date&limit={limit}")[1]["dag_runs"]


def task_states(run_id, dag=DAG):
    """{task: (trạng thái, số lần đã thử)} của một lượt DAG."""
    from urllib.parse import quote
    found = airflow("GET", f"/dags/{dag}/dagRuns/{quote(run_id, safe='')}/taskInstances")[1]["task_instances"]
    return {item["task_id"]: (item["state"], item["try_number"]) for item in found}


def settled():
    """Pipeline đã đọc hết Kafka và đã công bố đúng tới sự kiện cuối, không còn lượt DAG nào đang chạy."""
    latest = publication()
    if latest is None or any(run["state"] in ("running", "queued") for run in dag_runs(limit=5)):
        return None
    bronze = next(t for t in pipeline("GET", "/tables")[1]["tables"] if t["name"] == "bronze/cdc")
    if any(bronze["processed_offsets"][topic] != end_offset(topic) - 1 for topic in TOPICS.values()):
        return None
    last = {row["topic"]: row["last"] for row in lake("SELECT topic, max(offset_id) AS last FROM b GROUP BY topic", b="bronze/cdc")}
    return latest if latest["source_offsets"] == last else None


def wait_settled():
    """Chờ trạng thái đứng yên trước khi lấy mốc so sánh. Lỗi nếu không yên, vì mốc lấy lúc đó sẽ không tin được."""
    latest, seconds = wait_for(settled, SETTLE_SECONDS, 3)
    if not latest:
        states = [(run["dag_run_id"], run["state"]) for run in dag_runs(limit=3)]
        raise RuntimeError(f"pipeline chưa xử lý hết sự kiện sau {seconds:.0f} giây. Lượt DAG gần nhất: {states}")
    return latest


def facts_from_postgres():
    rows = admin_sql("capstone", FACTS_SQL.format(**TABLES)).stdout.splitlines()
    return [tuple(int(v) if i >= 5 else v for i, v in enumerate(line.split("|"))) for line in rows]


def check_consistent(t, latest, label=""):
    """Một lần công bố phải khớp ở mọi nơi: PostgreSQL nguồn, Silver, Gold, serving và API."""
    versions = latest["silver_versions"]
    for name in TABLES:
        path = f"silver/{name}"
        silver = {row["id"]: normalize(row) for row in lake("SELECT * REPLACE (strftime(updated_at, '%Y-%m-%dT%H:%M:%S.%f+00:00') AS updated_at) FROM s", s=(path, versions[path]))}
        source = database_rows(name)
        t.check(f"{label}{path} v{versions[path]} khớp từng dòng với {TABLES[name]}", silver == source, f"{len(silver)} dòng Silver, {len(source)} dòng nguồn")
    expected = facts_from_postgres()
    silver_views = {name: (f"silver/{name}", versions[f"silver/{name}"]) for name in TABLES}
    from_silver = [tuple(row.values()) for row in lake(FACTS_SQL.format(**{name: name for name in TABLES}), **silver_views)]
    gold = lake("SELECT * FROM g ORDER BY account_id", g=("gold/account_facts", latest["gold_version"]))
    as_tuples = [tuple(int(row[c]) if i >= 5 else row[c] for i, c in enumerate(FACTS_COLUMNS)) for row in gold]
    from_silver = [tuple(int(float(v)) if i >= 5 else v for i, v in enumerate(row)) for row in from_silver]
    t.check(f"{label}gold/account_facts v{latest['gold_version']} khớp SQL độc lập trên Silver và trên PostgreSQL", as_tuples == expected == from_silver,
            f"{len(as_tuples)} khách, {sum(r[6] for r in as_tuples)} đơn confirmed, tổng {sum(r[7] for r in as_tuples):,} VND, {sum(r[8] for r in as_tuples)} yêu cầu mở")
    published = serving()
    t.check(f"{label}serving.account_features trùng Gold, mọi dòng mang gold_version {latest['gold_version']}",
            {k: {c: row[c] for c in FACTS_COLUMNS} for k, row in published.items()} == {row["account_id"]: row for row in gold}
            and {row["gold_version"] for row in published.values()} == {latest["gold_version"]}, f"{len(published)} dòng")
    regions = {}
    for row in as_tuples:
        totals = regions.setdefault(row[2], [0, 0, 0, 0, 0])
        for i, value in enumerate((1, row[5], row[6], row[7], row[8])):
            totals[i] += value
    status, body = pipeline("GET", "/gold/region_summary")
    found = {r["region"]: [r[c] for c in ("accounts", "credit_vnd", "confirmed_orders", "confirmed_total_vnd", "open_credit_requests")] for r in body["regions"]}
    t.check(f"{label}/gold/region_summary bằng tổng theo vùng của account_facts", status == 200 and found == regions, f"{len(found)} vùng")


def contract_files():
    return sorted((ROOT / "contracts").glob("*.yaml"))


def verify(t):
    info = containers().get("pipeline")
    if not t.check("pipeline healthy", info and info["health"] == "healthy", info and f"{info['status']}, {info['health']}"):
        return
    ports = {b["HostPort"]: b["HostIp"] for binds in (info["ports"] or {}).values() for b in binds}
    t.check("pipeline chỉ mở 127.0.0.1:28116, giới hạn 2 GiB", ports == {"28116": "127.0.0.1"} and info["memory"] == 2 * GIB, ports)
    attached = {name.split("_", 1)[1] for name in info["networks"]}
    t.check("pipeline nối core-net và agents-net, không vào mạng models", attached == {"core-net", "agents-net"}, ", ".join(sorted(attached)))
    verify_usage(t, {"pipeline": info}, ["pipeline"])
    verify_api(t)

    status, body = airflow("GET", f"/dags/{DAG}")
    t.check("DAG nghiệp vụ đang bật, mỗi lúc một lượt", status == 200 and not body["is_paused"] and body["max_active_runs"] == 1, f"HTTP {status}")
    good = next((run for run in dag_runs() if run["run_type"] == "scheduled" and run["state"] == "success"), None)
    t.check("scheduler đã tự chạy thành công DAG nghiệp vụ", good, good and good["dag_run_id"])

    latest = wait_settled()
    t.check("Gold đã được công bố", True, f"gold_version {latest['gold_version']}, lúc {latest['published_at']}")
    rows = lake("SELECT topic, count(*) AS n, count(DISTINCT offset_id) AS d, max(offset_id) AS last FROM b GROUP BY topic ORDER BY topic", b="bronze/cdc")
    t.check("Bronze không trùng (topic, offset)", len(rows) == 3 and all(row["n"] == row["d"] for row in rows), rows)
    check_consistent(t, latest)

    names = [re.findall(r"^ {6}- name: (\w+)", path.read_text(encoding="utf-8"), re.M) for path in contract_files()]
    t.check("contract có từ 15 kiểm tra SQL", sum(map(len, names)) >= 15, ", ".join(f"{p.name} {len(n)}" for p, n in zip(contract_files(), names)))
    verdict = lake_json("manifests/business_contract.json")
    report = lake_json(verdict["report"])
    t.check("báo cáo contract gần nhất đạt, có đủ kiểm tra", report["ok"] and [c["check"] for c in report["checks"]] == re.findall(
        r"^ {6}- name: (\w+)", (ROOT / "contracts" / "business.yaml").read_text(encoding="utf-8"), re.M), f"lake/{verdict['report']}")


def verify_api(t):
    paths = ("/publication", "/facts/C-1", "/gold/region_summary", "/tables", "/lineage/events", "/metrics")
    for label, token in (("thiếu token", ""), ("sai token", "x" * 48)):
        codes = {pipeline("GET", path, token=token)[0] for path in paths} | {pipeline("POST", "/steps/bronze", {"airflow_run_id": "thu"}, token)[0]}
        t.check(f"mọi đường dẫn trả 401 khi {label}", codes == {401}, codes)
    t.check("/health không cần token", pipeline("GET", "/health", token="")[0] == 200)
    t.check("bước không tồn tại trả 404", pipeline("POST", "/steps/khong_co", {"airflow_run_id": "thu"})[0] == 404)
    t.check("khách không tồn tại trả 404", pipeline("GET", "/facts/C-0")[0] == 404)

    status, body = pipeline("GET", "/lineage/events?limit=200")
    events = body["events"] if status == 200 else []
    complete = [e for e in events if e["eventType"] == "COMPLETE"]
    started = {e["run"]["runId"] for e in events if e["eventType"] == "START"}
    t.check("lineage có START và COMPLETE cùng runId", complete and complete[-1]["run"]["runId"] in started | {complete[-1]["run"]["runId"]}
            and len({e["run"]["runId"] for e in complete} & started) >= len(complete) - 1, f"{len(events)} sự kiện, {len(complete)} COMPLETE")
    folder = re.fullmatch(r"lineage/\d{8}/.+\.json", events[0]["path"]) if events else None
    stored = lake_json(events[0]["path"]) if folder else None
    t.check("sự kiện đọc qua API trùng tệp trong MinIO", stored and stored == {k: v for k, v in events[0].items() if k != "path"}, events[0]["path"] if events else "")
    counted = [o for e in complete for o in e["outputs"] if o["name"] == "bronze/cdc"]
    t.check("đầu ra có version và rowCount", counted and all("rowCount" in o["outputFacets"]["outputStatistics"] and "version" in o["facets"] for o in counted))

    status, text = pipeline("GET", "/metrics")
    values = dict(line.rsplit(" ", 1) for line in text.splitlines() if line and not line.startswith("#"))
    latest = publication()
    t.check("gauge khớp manifest đã công bố", latest and float(values["day28_pipeline_gold_version"]) == latest["gold_version"]
            and (latest["cdc_delay_seconds"] is None or float(values["day28_pipeline_cdc_delay_seconds"]) == latest["cdc_delay_seconds"]),
            latest and f"gold_version {latest['gold_version']}, cdc_delay {latest['cdc_delay_seconds']}")
    bronze_ok = float(values.get('day28_pipeline_steps_total{outcome="ok",step="bronze"}', 0))
    t.check("bộ đếm bước Bronze có lần chạy ok", bronze_ok > 0, f"{bronze_ok:.0f} lần từ khi container khởi động")
    t.check("metrics không có mã khách hay mã lượt chạy", not re.search(r"[CORD]-\d|scheduled__|manual__", text))

    denied = role_sql("ingest", "capstone", "SELECT count(*) FROM crm.accounts")
    t.check("pipeline dùng role ingest, không đọc được bảng nguồn", "permission denied" in denied.stderr)
    denied = role_sql("agent_app", "capstone", "DELETE FROM serving.account_features")
    t.check("agent_app đọc được serving.account_features nhưng không sửa được", "permission denied" in denied.stderr
            and role_sql("agent_app", "capstone", "SELECT count(*) FROM serving.account_features").returncode == 0)


def unit(t):
    """Chạy trong container tạm không có mạng và không có bí mật."""
    image = containers()["pipeline"]["image"]
    result = subprocess.run(["docker", "run", "--rm", "--network", "none", "-v", f"{ROOT / 'contracts'}:/contracts:ro", image,
                             "python", "-W", "ignore", "-m", "unittest"], capture_output=True, text=True)
    summary = [line for line in result.stderr.splitlines() if line.startswith(("Ran ", "OK", "FAILED", "FAIL:", "ERROR:"))]
    t.check("unit test của services/pipeline", result.returncode == 0 and "OK" in summary, "; ".join(summary) or result.stderr[-300:])


GROUPS = {"unit": [("Unit test của pipeline", unit)], "verify": [("Pipeline nghiệp vụ", verify)]}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in GROUPS:
        sys.exit(__doc__)
    suite = Suite()
    for title, function in GROUPS[sys.argv[1]]:
        suite.run(title, function)
    suite.finish()
