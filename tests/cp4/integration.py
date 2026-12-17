"""Các kiểm tra có ghi ERP, có container tạm. Dòng thử mang khóa riêng của lần chạy và được xóa khi xong."""
import contextlib
import json
import os
import sys
import subprocess
from pathlib import Path

from credit_caps import check_caps
from gateway import SECRETS, api, bearer, client, code, direct, token, via_gateway
from harness import containers, docker_exec, unique, wait_for
from readonly import CAPS, PORTS, rows, value
from postgres import admin_sql
import documents

STUB = Path(__file__).with_name("stub_llm.py").read_text(encoding="utf-8")
LLM_TIMEOUT = 4


def unit(t):
    """Chạy trong container tạm không có mạng. Bí mật là giá trị giả do từng test tự đặt."""
    checks = subprocess.run([sys.executable, "-m", "unittest", "test_credit_caps"], cwd=Path(__file__).parent,
                            capture_output=True, text=True, timeout=15)
    t.check("unit test đối chiếu hạn mức", checks.returncode == 0, checks.stderr[-400:])
    for name in PORTS:
        module = name.replace("-", "_")
        for start in ([f"{module}/tests"] + (["day28_common/tests"] if name == "mcp-data" else [])):
            result = subprocess.run(["docker", "run", "--rm", "--network", "none", "--read-only", containers()[name]["image"], "python", "-W", "ignore", "-m", "unittest",
                                     "discover", "-s", start, "-t", "."], capture_output=True, text=True, timeout=120)
            summary = [line for line in result.stderr.splitlines() if line.startswith(("Ran ", "OK", "FAILED", "FAIL:", "ERROR:"))]
            t.check(f"unit test {start}", result.returncode == 0 and "OK" in summary, "; ".join(summary) or result.stderr[-300:])


def fingerprint():
    """Những gì test ghi không được làm thay đổi: nguồn CRM, đơn hàng và các yêu cầu có sẵn."""
    return {name: value(f"SELECT count(*) || ' ' || coalesce(md5(string_agg(x::text, '|' ORDER BY x.id)), '') FROM {name} x WHERE {where}") for name, where in (
        ("crm.accounts", "true"), ("erp.orders", "true"), ("erp.credit_requests", "idempotency_key IS NULL OR idempotency_key NOT LIKE 'cp4-test-%'"))}


def writes(t):
    run = unique("cp4-test")
    account, other = [row["id"] for row in rows("SELECT id FROM crm.accounts ORDER BY md5(id) LIMIT 2")]
    absent = f"C-{int(value('SELECT max(substr(id, 3)::bigint) FROM crm.accounts')) + 1}"
    request = lambda key, **changes: {"account_id": account, "requested_vnd": 123_000_000, "reason": "CP4 kiểm thử", "idempotency_key": f"{run}-{key}"} | changes  # noqa: E731
    written = lambda key="": rows(f"SELECT * FROM erp.credit_requests WHERE idempotency_key LIKE '{run}-{key}%'")  # noqa: E731
    analyst, before = token("analyst"), fingerprint()
    create = lambda args, jwt=analyst: via_gateway(jwt, "create_credit_request", args)  # noqa: E731
    try:
        (first,), (second,) = client([create(request("lap"))], [create(request("lap"))])
        found = written("lap")
        t.check("tạo rồi gửi lại cùng khóa: cùng một mã yêu cầu", first["body"]["created"] and not second["body"]["created"] and second["body"]["idempotent_replay"]
                and first["body"]["request_id"] == second["body"]["request_id"], f"{first['body']['request_id']}, {first['body']['status']}")
        t.check("PostgreSQL có đúng một dòng, đúng nội dung", len(found) == 1 and {k: found[0][k] for k in request("lap")} == request("lap") and found[0]["status"] == "submitted"
                and found[0]["id"] == first["body"]["request_id"], f"{len(found)} dòng, {found and found[0]['id']}")

        together, = client([create(request("dong-thoi"))] * 12)
        found, created = written("dong-thoi"), [r["body"].get("created") for r in together]
        t.check("12 lời gọi đồng thời cùng khóa: một lời gọi tạo, 11 lời gọi nhận lại", created.count(True) == 1 and created.count(False) == 11 and len({r["body"]["request_id"] for r in together}) == 1,
                f"mã {together[0]['body'].get('request_id')}")
        t.check("PostgreSQL có đúng một dòng sau 12 lời gọi đồng thời", len(found) == 1, f"{len(found)} dòng")
        n = len(written())

        for label, changes in (("số tiền", {"requested_vnd": 124_000_000}), ("khách", {"account_id": other}), ("lý do", {"reason": "khác"})):
            (result,), = client([create(request("lap", **changes))])
            t.check(f"cùng khóa, khác {label}: báo conflict", code(result) == "conflict", result.get("text"))
        (result,), = client([create(request("khach-la", account_id=absent))])
        t.check(f"khách không tồn tại ({absent}): not_found", code(result) == "not_found", result.get("text"))
        bad = [{"requested_vnd": 0}, {"requested_vnd": -5}, {"requested_vnd": 5_000_000_001}, {"requested_vnd": "123000000"}, {"requested_vnd": 1.5}, {"requested_vnd": True},
               {"reason": ""}, {"reason": "   "}, {"reason": "x" * 501}, {"reason": "a\nb"}, {"idempotency_key": "ngan"}, {"idempotency_key": run + "x" * 80},
               {"account_id": "C-1; DROP TABLE erp.orders"}, {"status": "approved"}]
        results, = client([create(request("sai", **changes)) for changes in bad])
        wrong = [str(changes)[:60] for changes, result in zip(bad, results) if code(result) != "invalid_argument"]
        t.check(f"{len(bad)} đầu vào sai đều bị từ chối", not wrong, "; ".join(wrong))
        jwts = {role: token(role) for role in ("viewer", "research")}
        refused, = client([step for role, jwt in jwts.items() for step in (create(request(role), jwt), direct("mcp-actions", jwt, "create_credit_request", request(role)))])
        t.check("viewer và research không ghi được, cả qua gateway lẫn gọi thẳng", [code(r) for r in refused] == ["forbidden"] * 4, [code(r) for r in refused])
        status, body = api("POST", "/tools/call", {"tool": "create_credit_request", "args": request("bo-qua-duyet")}, analyst)
        t.check("agent-api không có đường ghi bỏ qua người duyệt", status == 409 and body["detail"]["code"] == "approval_required", f"HTTP {status}")
        t.check("không ca lỗi nào để lại dòng trong ERP", len(written()) == n == 2, f"{len(written())} dòng của lần chạy này")
        (seen,), = client([via_gateway(analyst, "read_erp", {"kind": "credit_requests", "account_id": account, "limit": 100})])
        t.check("read_erp đọc lại được yêu cầu vừa tạo", first["body"]["request_id"] in {row["id"] for row in seen["body"]["rows"]})
    finally:
        admin_sql("capstone", f"DELETE FROM erp.credit_requests WHERE idempotency_key LIKE '{run}-%'")
    t.check("đã xóa dòng thử, dữ liệu có sẵn không đổi", not written() and fingerprint() == before, f"khóa {run}-*")


@contextlib.contextmanager
def temporary(service, *command, env=None, name=None, networks=("agents-net",), memory="384m", flags=()):
    """Container tạm cùng image với dịch vụ, không mở cổng trừ khi flags yêu cầu. Bí mật đi qua môi trường của tiến trình docker."""
    info, name = containers()[service], name or unique("cp4-test")
    found = {n.rsplit("_", 1)[1]: n for item in containers().values() for n in item["networks"] if "_" in n}
    variables = [flag for key in (env or {}) for flag in ("-e", key)]
    subprocess.run(["docker", "create", "--name", name, "--network", found[networks[0]], "--read-only", "--memory", memory, *variables, *flags, info["image"], *command],
                   env={**os.environ, **(env or {})}, capture_output=True, text=True, check=True)
    try:
        for network in networks[1:]:
            subprocess.run(["docker", "network", "connect", found[network], name], capture_output=True, check=True)
        subprocess.run(["docker", "start", name], capture_output=True, check=True)
        yield name
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def reachable(url):
    probe = "import sys, urllib.request as u; u.urlopen(sys.argv[1], timeout=3)"
    return wait_for(lambda: docker_exec("agent-api", "python", "-c", probe, url).returncode == 0, 60, 1)[0]


def research(t):
    """A2A với tìm kiếm thật. Chỉ phần sinh văn bản được thay bằng stub_llm.py, chạy cạnh một research-agent tạm cùng image.
    Dịch vụ research-agent chính không bị trỏ sang stub, nên không có đường nào để stub lọt vào hệ đang chạy."""
    agent, trace = unique("cp4-test-agent"), "c" * 32
    with temporary("agent-api", "python", "-c", STUB) as stub, temporary("research-agent", name=agent, env={
            "JWT_SECRET": SECRETS["JWT_SECRET"], "A2A_TOKEN": SECRETS["A2A_TOKEN"], "LITELLM_URL": f"http://{stub}:9000", "LITELLM_API_KEY": "khong-phai-key-that",
            "LLM_TIMEOUT": str(LLM_TIMEOUT), "RESEARCH_AGENT_URL": f"http://{agent}:8000/"}):
        if not t.check("research-agent tạm và stub đã sẵn sàng", reachable(f"http://{stub}:9000/seen") and reachable(f"http://{agent}:8000/health")):
            return
        step = lambda question, value=SECRETS["A2A_TOKEN"], **more: {"kind": "a2a", "url": f"http://{agent}:8000", "question": question, "timeout": 30,  # noqa: E731
                                                                     "headers": bearer(value) | {"traceparent": f"00-{trace}-{'2' * 16}-01"}, **more}
        before, total = fingerprint(), value("SELECT count(*) FROM erp.credit_requests")
        (good,), (plain,), (refused,), (slow, broken, invented, unsourced) = client(
            [step(CAPS)], [step(CAPS, streaming=False)], [step(CAPS, "sai-token")],
            [step(f"{CAPS} {marker}") for marker in ("THỬ CHẬM", "THỬ LỖI", "THỬ BỊA NGUỒN", "THỬ KHÔNG NGUỒN")])
        stored = documents.files()
        t.check("client A2A nhận đủ các trạng thái tới khi hoàn tất", good.get("states", [])[:1] == ["TASK_STATE_SUBMITTED"] and "TASK_STATE_WORKING" in good["states"]
                and good["states"][-1] == "TASK_STATE_COMPLETED", " > ".join(s.removeprefix("TASK_STATE_").lower() for s in good.get("states", [])) or good)
        answer, sources = good["artifacts"].get("answer", ""), good["artifacts"].get("sources")
        t.check("có danh sách nguồn, mọi nguồn là tài liệu viewer được đọc", sources and all(stored[s]["min_role"] == "viewer" for s in sources), sources)
        caps = check_caps(stored["DOC-CREDIT-03"]["content"], answer)
        t.check("đúng hạn mức của từng phân khúc theo DOC-CREDIT-03", all(caps.values()), caps)
        t.check("gọi kiểu không streaming cũng nhận kết quả đó", plain.get("artifacts") == good["artifacts"] and plain["states"][-1] == "TASK_STATE_COMPLETED", f"{plain['seconds']} giây")
        t.check("sai token: client A2A không nhận được tác vụ", "401" in refused.get("error", ""), refused.get("error"))
        for label, result, text in (("LLM quá chậm", slow, "không trả lời kịp"), ("LLM trả HTTP 500", broken, "không gọi được mô hình"),
                                    ("LLM bịa mã nguồn", invented, "không có trong kết quả"), ("LLM không trích nguồn", unsourced, "không trích nguồn")):
            t.check(f"{label}: tác vụ failed, có lý do, không trả câu trả lời", result.get("states", [])[-1:] == ["TASK_STATE_FAILED"] and text in result["messages"][-1] and not result["artifacts"],
                    f"{result['seconds']} giây, {result.get('messages', [''])[-1]}" if "states" in result else result)
        t.check(f"LLM chậm vẫn dừng trong giới hạn {LLM_TIMEOUT} giây cộng thời gian tìm", slow["seconds"] < LLM_TIMEOUT + 8, f"{slow['seconds']} giây")
        seen = json.loads(docker_exec("agent-api", "python", "-c", "import sys, urllib.request as u; print(u.urlopen(sys.argv[1], timeout=5).read().decode())", f"http://{stub}:9000/seen").stdout)
        t.check("LLM chỉ được gọi một lần mỗi tác vụ, dùng alias llm và key riêng", len(seen) == 6 and {(s["path"], s["model"], s["key"]) for s in seen} == {("/v1/chat/completions", "llm", "Bearer khong-phai-key-that")}, f"{len(seen)} lần")
        t.check("tài liệu gửi cho LLM chỉ gồm loại viewer được đọc", all(stored[d]["min_role"] == "viewer" for s in seen for d in s["documents"]), seen[0]["documents"])
        logs = subprocess.run(["docker", "logs", "--since", "5m", containers()["mcp-knowledge"]["id"]], capture_output=True, text=True)
        t.check("traceparent đi từ client A2A tới LLM và tới log của mcp-knowledge", all(s["traceparent"].split("-")[1] == trace for s in seen)
                and "tool=search_documents role=research outcome=ok" in logs.stdout + logs.stderr and f"trace={trace}" in logs.stdout + logs.stderr, trace)
        t.check("các tác vụ A2A không tạo yêu cầu hạn mức nào", fingerprint() == before and value("SELECT count(*) FROM erp.credit_requests") == total, f"{total} yêu cầu")


def gateway_down(t):
    """agent-api tạm trỏ tới một gateway không tồn tại. Nếu có đường gọi thẳng MCP server thì lời gọi này sẽ thành công."""
    env = {name: SECRETS[name] for name in ("JWT_SECRET", "ANALYST_PASSWORD", "VIEWER_PASSWORD", "A2A_TOKEN", "SANDBOX_TOKEN")} | {
        "PGHOST": "postgres", "PGDATABASE": "agent", "PGUSER": "agent_state", "PGPASSWORD": SECRETS["AGENT_DB_PASSWORD"],
        "LITELLM_API_KEY": "khong-dung", "LITELLM_URL": "http://khong-co-gateway:4000"}
    script = ("import json, os, sys, urllib.request as u, urllib.error as e\n"
              "r = u.Request(sys.argv[1], json.dumps({'tool': 'read_crm', 'args': {'limit': 1}}).encode(), {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + sys.stdin.read()})\n"
              "try: a = u.urlopen(r, timeout=40); print(a.status, a.read().decode())\n"
              "except e.HTTPError as x: print(x.code, x.read().decode())")
    with temporary("agent-api", env=env, networks=("agents-net", "core-net"), memory="512m") as name:
        if not t.check("agent-api tạm đã sẵn sàng", reachable(f"http://{name}:8000/health")):
            return
        answer = docker_exec("agent-api", "python", "-c", script, f"http://{name}:8000/tools/call", stdin=token("analyst")).stdout.strip()
        t.check("gateway hỏng: agent-api báo 502, không gọi thẳng MCP và không lộ địa chỉ nội bộ", answer.startswith("502") and "khong-co-gateway" not in answer and "rows" not in answer, answer)


def live(t):
    """MỘT tác vụ thật qua research-agent chính, gọi LLM tính phí một lần. Chỉ chạy khi người dùng chủ động gọi make test-a2a-live."""
    if os.environ.get("SKIP_CHAT") == "1":
        return t.skip("A2A với LLM thật", "SKIP_CHAT=1")
    total = value("SELECT count(*) FROM erp.credit_requests")
    (result,), = client([{"kind": "a2a", "url": "http://research-agent:8000", "question": CAPS, "headers": bearer(SECRETS["A2A_TOKEN"]), "timeout": 110, "card_url": "http://research-agent:8000/"}])
    answer = result.get("artifacts", {}).get("answer", "")
    t.check("tác vụ hoàn tất", result.get("states", [])[-1:] == ["TASK_STATE_COMPLETED"], result if "error" in result else f"{result['seconds']} giây, {result['messages'][-1:]}")
    t.check("trích đúng DOC-CREDIT-03", "DOC-CREDIT-03" in (result.get("artifacts", {}).get("sources") or []) and "[DOC-CREDIT-03]" in answer, answer)
    for name, correct in check_caps(documents.files()["DOC-CREDIT-03"]["content"], answer).items():
        t.check(f"nêu đúng trần của {name}", correct)
    t.check("không tạo yêu cầu hạn mức", value("SELECT count(*) FROM erp.credit_requests") == total)
