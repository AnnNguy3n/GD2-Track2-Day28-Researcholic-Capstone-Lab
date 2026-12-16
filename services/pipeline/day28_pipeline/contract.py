"""Đọc contract YAML kiểu ODCS và chạy từng kiểm tra SQL trên Silver. Dùng chung cho nghiệp vụ và tài liệu."""
import hashlib
import re
from datetime import datetime, timezone

import yaml

from . import config
from .lake import query
from .metrics import CONTRACT_FAILURES
from .registry import NotReady, Rejected

# Mỗi kiểm tra trả số dòng vi phạm. Bắt buộc viết đúng dạng này để lấy lại được chính các dòng đó cho quarantine.
COUNT = re.compile(r"^\s*SELECT\s+count\(\*\)\s+AS\s+violations\s+FROM\s", re.IGNORECASE)
QUARANTINE_ROWS = 1000


def load(name):
    """Trả (tài liệu YAML, mã băm, {bảng: đường dẫn}, danh sách kiểm tra)."""
    content = (config.CONTRACTS_DIR / f"{name}.yaml").read_bytes()
    document = yaml.safe_load(content)
    tables, checks = {}, []
    for dataset in document["schema"]:
        tables[dataset["name"]] = dataset["physicalName"]
        for rule in dataset.get("quality", []):
            if rule["type"] != "sql" or rule["mustBe"] != 0 or not COUNT.match(rule["query"]):
                raise ValueError(f"{name}.yaml: kiểm tra {rule['name']} phải là SQL dạng SELECT count(*) AS violations FROM ..., mustBe 0")
            checks.append({"dataset": dataset["name"], "name": rule["name"], "description": rule["description"], "query": rule["query"]})
    if len({check["name"] for check in checks}) != len(checks) or not checks:
        raise ValueError(f"{name}.yaml: tên kiểm tra bị trùng hoặc không có kiểm tra nào")
    return document, hashlib.sha256(content).hexdigest(), tables, checks


def evaluate(checks, tables):
    """Chạy mọi kiểm tra, không dừng ở lỗi đầu tiên. Trả (kết quả từng kiểm tra, các dòng vi phạm)."""
    results, bad_rows = [], []
    for check in checks:
        violations = query(check["query"], **tables).column("violations")[0].as_py()
        results.append({"dataset": check["dataset"], "check": check["name"], "description": check["description"], "violations": violations})
        if violations:
            rows = query(f"SELECT * FROM ({COUNT.sub('SELECT * FROM ', check['query'])}) LIMIT {QUARANTINE_ROWS}", **tables).to_pylist()
            bad_rows += [{"dataset": check["dataset"], "check": check["name"], "row": row} for row in rows]
    return results, bad_rows


def enforce(run, name):
    """Kiểm bộ Silver hiện tại của nhóm. Luôn ghi báo cáo và kết luận, rồi mới báo lỗi nếu có vi phạm."""
    document, digest, paths, checks = load(name)
    silver = run.manifest(f"{name}_silver")
    tables = {dataset: run.read(path, silver["versions"][path]) for dataset, path in paths.items()}
    results, bad_rows = evaluate(checks, tables)
    failed = [result for result in results if result["violations"]]

    now = datetime.now(timezone.utc)
    quarantine = None
    if failed:
        # Tên theo phiên bản Silver, nên DAG chạy lại trên cùng dữ liệu lỗi sẽ ghi đè thay vì sinh thêm tệp mỗi phút.
        label = "-".join(f"{path.split('/')[-1]}_v{version}" for path, version in sorted(silver["versions"].items()))
        quarantine = run.lake.put(f"quarantine/{name}/{label}.json", {
            "contract": document["id"], "silver_versions": silver["versions"], "airflow_run_id": run.airflow_run_id,
            "quarantined_at": now.isoformat(), "rows": bad_rows})
        run.wrote(quarantine, rows=len(bad_rows))
    report = run.lake.put(f"contracts/{name}/{now:%Y%m%d}/{now:%H%M%S}-{run.run_id}.json", {
        "contract": document["id"], "contract_version": document["version"], "contract_sha256": digest, "ok": not failed,
        "checked_at": now.isoformat(), "airflow_run_id": run.airflow_run_id, "run_id": run.run_id,
        "silver_versions": silver["versions"], "source_offsets": silver["source_offsets"], "quarantine": quarantine, "checks": results})
    run.wrote(report, rows=len(results))
    previous = run.lake.get(f"manifests/{name}_contract.json") or {}
    verdict = {"ok": not failed, "silver_versions": silver["versions"], "contract_sha256": digest}
    # Ghi kết luận trước khi báo lỗi. Gold và publish đọc tệp này nên gọi thẳng API cũng không vượt qua được.
    run.lake.put(f"manifests/{name}_contract.json", {**verdict, "report": report, "checked_at": now.isoformat()})
    if failed:
        for result in failed:
            CONTRACT_FAILURES.labels(result["dataset"], result["check"]).inc()
        total = sum(result["violations"] for result in failed)
        raise Rejected({"message": f"contract {name}: {len(failed)}/{len(checks)} kiểm tra không đạt, {total} dòng vi phạm",
                        "changed": False, "failed": failed, "report": report, "quarantine": quarantine})
    return {"changed": any(previous.get(key) != value for key, value in verdict.items()), "ok": True, "checks": len(checks), "report": report}


def require_passed(run, name):
    """Trả manifest của bộ Silver hiện tại, chỉ khi chính bộ đó đã đạt bản contract đang dùng."""
    silver, verdict = run.manifest(f"{name}_silver"), run.manifest(f"{name}_contract")
    if not verdict["ok"]:
        raise NotReady(f"contract {name} gần nhất không đạt, xem {verdict['report']}")
    if verdict["silver_versions"] != silver["versions"] or verdict["contract_sha256"] != load(name)[1]:
        raise NotReady(f"bộ Silver hoặc contract {name} đã đổi sau lần kiểm gần nhất, chạy lại bước contract")
    return silver
