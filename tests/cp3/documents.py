"""Phần Lâm: tài liệu chính sách, contract, embedding qua LiteLLM và tìm kiếm trong Qdrant.

Chạy riêng: python tests/cp3/documents.py verify|changes   (cần đủ profile core, data, agents)
  verify  : chỉ đọc. Qdrant phải khớp data/documents, tìm đúng tài liệu và đúng quyền.
  changes : thêm, sửa, xóa một tệp tạm trong data/documents rồi đưa về như cũ.
"""
import json
import math
import sys
import tempfile
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "cp2"), str(ROOT / "tests" / "cp1")]
from harness import SECRETS, Suite, http, wait_for  # noqa: E402

from lakehouse import dag_runs, lake_json, task_states  # noqa: E402
from orchestrator import airflow  # noqa: E402

DAG = "policy_documents"
TASKS = ("docs_bronze", "docs_silver", "docs_contract", "docs_embed")
FOLDER = ROOT / "data" / "documents"
TEMPORARY = FOLDER / "DOC-OPS-99.json"
QDRANT, LITELLM = "http://127.0.0.1:28107", "http://127.0.0.1:28108"
# Vai trò đọc được tài liệu có min_role nào.
ALLOWED = {"viewer": ["viewer"], "analyst": ["viewer", "analyst"], "admin": ["viewer", "analyst", "admin"]}
MAX_TOKENS = 512  # giới hạn của model đang chạy trong vLLM
QUESTION = "Ai được phê duyệt hạn mức tín dụng?"
# (câu hỏi, vai trò, nhóm hoặc None, tài liệu phải có trong 3 kết quả đầu)
VARIANTS = [
    ("Gửi lại yêu cầu có bị tạo trùng không?", "viewer", None, "DOC-CREDIT-06"),
    ("Người nào có quyền duyệt yêu cầu nâng hạn mức?", "viewer", None, "DOC-CREDIT-04"),
    ("Vai trò viewer có được duyệt hạn mức không?", "viewer", "credit", "DOC-CREDIT-04"),
    ("Hạn mức được tăng tối đa bao nhiêu phần trăm?", "viewer", None, "DOC-CREDIT-02"),
    ("Trần hạn mức của khách enterprise là bao nhiêu?", "viewer", "credit", "DOC-CREDIT-03"),
    ("Doanh thu xác nhận có tính đơn đã thanh toán không?", "viewer", "data", "DOC-DATA-02"),
    ("Máy in được bảo hành mấy tháng?", "viewer", None, "DOC-VENDOR-02"),
    ("Lộ dữ liệu khách hàng thì làm gì?", "admin", None, "DOC-PRIVACY-05"),
]


def files():
    """{doc_id: nội dung tệp} đọc thẳng từ data/documents."""
    return {d["id"]: d for d in (json.loads(p.read_text(encoding="utf-8")) for p in sorted(FOLDER.glob("*.json")))}


def qdrant(method, path, body=None):
    status, _, text = http(method, QDRANT + path, body, {"api-key": SECRETS["QDRANT_API_KEY"]}, 30)
    if status != 200:
        raise RuntimeError(f"Qdrant trả HTTP {status} cho {path}")
    return json.loads(text)["result"]


def points():
    """{doc_id: (point id, payload)} của cả collection."""
    page = qdrant("POST", "/collections/docs/points/scroll", {"limit": 1000, "with_payload": True})
    return {p["payload"]["doc_id"]: (p["id"], p["payload"]) for p in page["points"]}


def embed(text):
    """Trả (vector, số token) của một đoạn, gọi bằng key dành cho mcp-knowledge."""
    status, _, body = http("POST", f"{LITELLM}/v1/embeddings", {"model": "embed", "input": [text]},
                           {"Authorization": f"Bearer {SECRETS['LITELLM_KEY_MCP_KNOWLEDGE']}"}, 60)
    if status != 200:
        raise RuntimeError(f"LiteLLM trả HTTP {status}")
    body = json.loads(body)
    return body["data"][0]["embedding"], body["usage"]["prompt_tokens"]


def search(question, role, category=None, limit=5):
    """Tìm như mcp-knowledge sẽ làm ở CP4: nhúng câu hỏi bằng cùng alias, lọc quyền ngay trong truy vấn Qdrant."""
    must = [{"key": "min_role", "match": {"any": ALLOWED[role]}}] + ([{"key": "category", "match": {"value": category}}] if category else [])
    found = qdrant("POST", "/collections/docs/points/query", {
        "query": embed(question)[0], "filter": {"must": must}, "limit": limit, "with_payload": True})["points"]
    return [{"rank": i, "score": round(p["score"], 3), **p["payload"]} for i, p in enumerate(found, 1)]


def short(results):
    return ", ".join(f"{r['rank']}. {r['doc_id']} {r['score']}" for r in results)


def run_dag(dag=DAG):
    """Chạy tay một lượt DAG và chờ xong. Trả (run id, trạng thái, trạng thái từng task)."""
    status, body = airflow("POST", f"/dags/{dag}/dagRuns", {})
    if status != 200:
        raise RuntimeError(f"Airflow trả HTTP {status} khi chạy {dag}")
    return wait_run(body["dag_run_id"], dag)


def wait_run(run_id, dag=DAG, seconds=240):
    state, _ = wait_for(lambda: next((r["state"] for r in dag_runs(dag) if r["dag_run_id"] == run_id and r["state"] in ("success", "failed")), None), seconds, 2)
    if not state:
        raise RuntimeError(f"{run_id} chưa xong sau {seconds} giây")
    return run_id, state, {task: value[0] for task, value in task_states(run_id, dag).items()}


def verify(t):
    documents = files()
    roles = {role: sum(d["min_role"] == role for d in documents.values()) for role in ALLOWED}
    t.check("có từ 40 tài liệu, đủ bảy nhóm và ba mức quyền", len(documents) >= 40 and len({d["category"] for d in documents.values()}) == 7 and all(roles.values()), f"{len(documents)} tài liệu, {roles}")
    status, body = airflow("GET", f"/dags/{DAG}")
    t.check("DAG tài liệu đang bật và có lịch", status == 200 and not body["is_paused"] and body["schedule_interval"], f"{(body.get('schedule_interval') or {}).get('seconds')} giây một lượt")
    good = next((run["dag_run_id"] for run in dag_runs(DAG) if run["state"] == "success"), None)
    t.check("DAG tài liệu đã chạy thành công", good, good)

    info = qdrant("GET", "/collections/docs")
    vectors = info["config"]["params"]["vectors"]
    t.check("collection docs 384 chiều, Cosine, có index cho trường lọc", (vectors["size"], vectors["distance"]) == (384, "Cosine")
            and {"doc_id", "category", "min_role"} <= set(info["payload_schema"]), f"{info['points_count']} điểm")
    stored = points()
    same = {k: {"id": p["doc_id"], **{f: p[f] for f in ("title", "category", "min_role", "content")}} for k, (_, p) in stored.items()}
    t.check("payload trong Qdrant khớp từng tệp, không thừa không thiếu", same == documents, f"{len(stored)} điểm, {len(documents)} tệp")
    # Mô phỏng sửa một tệp mà không đổi số lượng, không chạm vào dữ liệu của DAG.
    import up
    with tempfile.TemporaryDirectory() as tmp, patch.object(up, "ROOT", Path(tmp)):
        folder = Path(tmp) / "data" / "documents"
        folder.mkdir(parents=True)
        for key, doc in documents.items():
            (folder / f"{key}.json").write_text(json.dumps(doc), encoding="utf-8")
        ready, _ = up.index_state(SECRETS)
        key = next(iter(documents))
        changed = {**documents[key], "content": documents[key]["content"] + " Đã cập nhật."}
        (folder / f"{key}.json").write_text(json.dumps(changed), encoding="utf-8")
        stale, detail = up.index_state(SECRETS)
        t.check("make up nhận ra một revision cũ dù số điểm không đổi", ready and not stale, detail)
    manifest = lake_json("manifests/documents_index.json")
    t.check("manifest chỉ mục khớp Qdrant", manifest and manifest["points"] == len(stored), manifest and manifest["silver_versions"])

    longest = max((d["content"] for d in documents.values()), key=len)
    vector, tokens = embed(longest)
    other, _ = embed(longest.rstrip(".").rsplit(" ", 4)[0] + " máy bay màu xanh.")
    distance = 1 - sum(a * b for a, b in zip(vector, other)) / math.sqrt(sum(a * a for a in vector) * sum(b * b for b in other))
    t.check(f"nội dung dài nhất dưới giới hạn {MAX_TOKENS} token và được đọc tới cuối", tokens <= MAX_TOKENS and distance > 1e-4,
            f"{tokens} token, đổi bốn từ cuối làm vector lệch {distance:.4f}")

    results = search(QUESTION, "viewer")
    t.check(f"\"{QUESTION}\" trả DOC-CREDIT-04 ở hạng 1", results[0]["doc_id"] == "DOC-CREDIT-04", short(results))
    t.check("nội dung trả về đúng tệp gốc và nêu analyst, admin", results[0]["content"] == documents["DOC-CREDIT-04"]["content"]
            and "analyst hoặc admin được phê duyệt" in results[0]["content"], f"min_role {results[0]['min_role']}")
    for question, role, category, wanted in VARIANTS:
        results = search(question, role, category)
        rank = next((r["rank"] for r in results if r["doc_id"] == wanted), None)
        t.check(f"\"{question}\" ({role}{', nhóm ' + category if category else ''}) có {wanted} trong 3 kết quả đầu", rank and rank <= 3, short(results[:3]))
    for role, allowed in ALLOWED.items():
        found = search("Quy định nội bộ của công ty", role, limit=1000)
        expected = {k for k, d in documents.items() if d["min_role"] in allowed}
        t.check(f"{role} chỉ tìm thấy tài liệu được phép", {r["doc_id"] for r in found} == expected, f"{len(found)}/{len(documents)} tài liệu")
    found = search(QUESTION, "admin", "vendor", 1000)
    t.check("lọc theo nhóm chỉ trả đúng nhóm", {r["doc_id"] for r in found} == {k for k, d in documents.items() if d["category"] == "vendor"}, f"{len(found)} tài liệu vendor")


def changes(t):
    if TEMPORARY.exists():
        raise RuntimeError(f"{TEMPORARY.name} đã có sẵn, không ghi đè")
    question = "Quy định gửi xe đạp ở tầng hầm"
    document = {"id": "DOC-OPS-99", "title": "Gửi xe đạp ở tầng hầm", "category": "ops", "min_role": "analyst", "content": "Nhân viên gửi xe đạp ở tầng hầm B2 và lấy vé tại quầy lễ tân."}
    write = lambda value: TEMPORARY.write_text(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), encoding="utf-8")  # noqa: E731
    run_dag()  # bắt đầu từ chỉ mục đã khớp tệp
    before = points()
    try:
        write(document)
        run_id, state, _ = run_dag()
        results = search(question, "analyst")
        t.check("thêm tệp: tìm thấy ở hạng 1", state == "success" and results[0]["doc_id"] == "DOC-OPS-99", f"{run_id}, {short(results[:2])}")
        t.check("tài liệu analyst không lộ cho viewer", "DOC-OPS-99" not in {r["doc_id"] for r in search(question, "viewer", limit=1000)})
        first = points()["DOC-OPS-99"]

        write({**document, "min_role": "viewer", "content": "Từ nay nhân viên gửi xe đạp ở tầng hầm B3, không cần lấy vé."})
        run_id, state, _ = run_dag()
        results = search(question, "viewer")
        t.check("sửa tệp: nội dung và quyền mới có hiệu lực", state == "success" and results[0]["doc_id"] == "DOC-OPS-99" and "B3" in results[0]["content"], run_id)
        current = points()
        t.check("sửa là ghi đè đúng điểm cũ, không sinh điểm trùng", current["DOC-OPS-99"][0] == first[0] and len(current) == len(before) + 1, f"point {first[0]}, {len(current)} điểm")

        run_id, state, tasks = run_dag()
        t.check("chạy lại khi không đổi: các bước sau được bỏ qua", state == "success" and tasks == dict.fromkeys(TASKS, "skipped") | {"docs_bronze": "success"} and points() == current, f"{run_id}, {tasks}")

        write({**document, "min_role": "giam_doc"})
        run_id, state, tasks = run_dag()
        t.check("tài liệu sai quyền: contract rớt, không embed", state == "failed" and (tasks["docs_contract"], tasks["docs_embed"]) == ("failed", "upstream_failed"), f"{run_id}, {tasks}")
        verdict = lake_json("manifests/documents_contract.json")
        report = lake_json(verdict["report"])
        failed = [c["check"] for c in report["checks"] if c["violations"]]
        t.check("báo cáo nêu đúng kiểm tra rớt, Qdrant giữ nguyên", not report["ok"] and failed == ["documents_min_role_domain"] and points() == current, f"lake/{verdict['report']}")
    finally:
        TEMPORARY.unlink(missing_ok=True)
        run_id, state, tasks = run_dag()
    t.check("xóa tệp: điểm biến mất, chỉ mục trở lại như ban đầu", state == "success" and points() == before, f"{run_id}, {len(before)} điểm")
    t.check("không còn tìm thấy tài liệu đã xóa", "DOC-OPS-99" not in {r["doc_id"] for r in search(question, "admin", limit=1000)})


GROUPS = {"verify": [("Tài liệu và tìm kiếm", verify)], "changes": [("Thêm, sửa, xóa tài liệu", changes)]}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in GROUPS:
        sys.exit(__doc__)
    suite = Suite()
    for title, function in GROUPS[sys.argv[1]]:
        suite.run(title, function)
    suite.finish()
