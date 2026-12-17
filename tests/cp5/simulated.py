"""Hội thoại, duyệt người, bộ nhớ và A2A khi phần sinh văn bản được mô phỏng.

Chạy một agent-api tạm và một research-agent tạm cùng image với hệ đang chạy, sau một LiteLLM tạm cùng cấu hình mà nhà cung cấp là stub_llm.py.
Đồ thị, HTTP, Postgres, LiteLLM, MCP, A2A, Qdrant và sandbox đều là thật. Dịch vụ chính không bị trỏ sang stub lần nào."""
import concurrent.futures
import contextlib
import json
import re
import subprocess
import time

from base import REQUESTS, ROOT, SECRETS, Person, agent_sql, containers, cp4, docker_exec, forget, leftovers, primes_below, rows, value
from credit_caps import check_caps
from harness import http, unique, wait_for
from integration import fingerprint, reachable, temporary
from base import remove_request, test_key
import documents
import lakehouse

STUB = (ROOT / "tests" / "cp5" / "stub_llm.py").read_text(encoding="utf-8")
WRITE = "create_credit_request"
KEYLESS = "khong-phai-khoa-that"


class World:
    """Các container tạm của một lượt kiểm."""

    def __init__(self, run, stub, agent):
        self.keys = []
        self.run, self.stub, self.agent = run, stub, agent
        self.marker = f"kiểm thử {run}"  # nằm trong lý do của mọi yêu cầu thử, dùng để đếm và dọn

    def base(self):
        bound = subprocess.run(["docker", "port", self.agent, "8000/tcp"], capture_output=True, text=True, check=True).stdout.split()[0]
        return f"http://{bound}"

    def person(self, role, name=None):
        return Person(role, f"{self.run}-{name or role}", self.base)

    def stub_call(self, method, path, body=None):
        script = ("import sys, urllib.request as u\nd = sys.stdin.buffer.read()\n"
                  "print(u.urlopen(u.Request(sys.argv[2], d or None, method=sys.argv[1]), timeout=10).read().decode())")
        result = docker_exec("agent-api", "python", "-c", script, method, f"http://{self.stub}:9000{path}", stdin=json.dumps(body, ensure_ascii=False) if body else "")
        return json.loads(result.stdout)

    def script(self, message, *steps):
        """Nạp các quyết định của "mô hình" cho một câu hỏi rồi trả lại chính câu đó."""
        self.stub_call("POST", "/script", {message: list(steps)})
        return message

    def restart(self):
        subprocess.run(["docker", "restart", "-t", "20", self.agent], capture_output=True, check=True)
        return wait_for(self.ready, 60, 1)[1]

    def ready(self):
        with contextlib.suppress(subprocess.CalledProcessError, IndexError):
            return http("GET", self.base() + "/health", timeout=3)[0] == 200

    def written(self, extra=""):
        return rows(f"SELECT * FROM erp.credit_requests WHERE reason LIKE '%{self.marker}%' {extra} ORDER BY id")

    def metrics(self):
        return cp4.samples(http("GET", self.base() + "/metrics", headers=cp4.bearer(SECRETS["METRICS_TOKEN"]))[2])


def use(*calls):
    return {"tools": [list(call) for call in calls]}


def dotted(amount):
    return f"{amount:,}".replace(",", ".")


ECHO = {"echo": True}


@contextlib.contextmanager
def world():
    run = unique("cp5-test")
    names = {kind: f"{run}-{kind}" for kind in ("stub", "litellm", "research", "agent")}
    database = {"PGHOST": "postgres", "PGDATABASE": "agent", "PGUSER": "agent_state", "PGPASSWORD": SECRETS["AGENT_DB_PASSWORD"]}
    gateway = {"LITELLM_URL": f"http://{names['litellm']}:4000"}
    shared = {name: SECRETS[name] for name in ("JWT_SECRET", "A2A_TOKEN")} | gateway
    with contextlib.ExitStack() as stack:
        stack.enter_context(temporary("agent-api", "python", "-c", STUB, name=names["stub"]))
        # LiteLLM tạm dùng chung config.yaml và database, nên virtual key, danh sách MCP và cách chuyển JWT giống hệt bản chính.
        stack.enter_context(temporary("litellm", "--config", "/app/config.yaml", "--port", "4000", name=names["litellm"], networks=("agents-net", "core-net"), memory="2g", env={
            "LLM_MODEL": "openai/mo-phong", "LLM_API_KEY": KEYLESS, "OPENAI_BASE_URL": f"http://{names['stub']}:9000/v1", "LITELLM_MASTER_KEY": SECRETS["LITELLM_MASTER_KEY"],
            "OTEL_SDK_DISABLED": "true", "LANGFUSE_HOST": "http://langfuse-web:3000",  # bản tạm không gửi trace, và không bao giờ rơi về cloud.langfuse.com
            "DATABASE_URL": f"postgresql://litellm:{SECRETS['LITELLM_DB_PASSWORD']}@postgres:5432/litellm"},
            flags=("--read-only=false", "-v", f"{ROOT}/config/litellm/config.yaml:/app/config.yaml:ro", "-v", f"{ROOT}/config/litellm/redact.py:/app/redact.py:ro")))
        stack.enter_context(temporary("research-agent", name=names["research"], env=shared | {"LITELLM_API_KEY": SECRETS["LITELLM_KEY_RESEARCH_AGENT"]}))
        stack.enter_context(temporary("agent-api", name=names["agent"], networks=("agents-net", "core-net", "sandbox-net"), memory="512m", flags=("-p", "127.0.0.1::8000"), env=shared | database | {
            name: SECRETS[name] for name in ("METRICS_TOKEN", "ANALYST_PASSWORD", "VIEWER_PASSWORD", "SANDBOX_TOKEN")} | {
            "LITELLM_API_KEY": SECRETS["LITELLM_KEY_AGENT_API"], "RESEARCH_URL": f"http://{names['research']}:8000/"}))
        it = World(run, names["stub"], names["agent"])
        try:
            started = time.monotonic()
            if not (reachable(f"http://{names['stub']}:9000/") and wait_for(lambda: reachable(f"http://{names['litellm']}:4000/health/liveliness"), 120, 1)[0]
                    and reachable(f"http://{names['research']}:8000/health") and wait_for(it.ready, 60, 1)[0]):
                raise RuntimeError("các container tạm chưa sẵn sàng")
            print(f"  (4 container tạm sẵn sàng sau {time.monotonic() - started:.0f} giây)")
            yield it
        finally:
            for key in it.keys:
                remove_request(key)
            forget(run)


def account(offset=0):
    return rows(f"SELECT * FROM crm.accounts ORDER BY md5(id || 'cp5') LIMIT 1 OFFSET {offset}")[0]


def conversation(t, w):
    analyst, picked = w.person("analyst"), account()
    question = w.script(f"Hạn mức tín dụng của {picked['id']} là bao nhiêu?", use(("read_crm", {"account_id": picked["id"]})), ECHO)
    trace = f"{time.time_ns():032x}"
    status, body = analyst.chat(question, traceparent=f"00-{trace}-{'3' * 16}-01")
    t.check("POST /chat không gửi thread_id: tự tạo, trả đủ trường", status == 200 and set(body) == {"thread_id", "status", "answer", "tool_calls", "denied_tools"} and body["thread_id"], body if status != 200 else sorted(body))
    t.check("kết quả công cụ trong câu trả lời khớp PostgreSQL", body["tool_calls"] == ["read_crm"] and all(str(picked[k]) in body["answer"] for k in ("display_name", "region", "credit_vnd")), body["answer"][:160])
    logs = subprocess.run(["docker", "logs", "--since", "2m", containers()["mcp-data"]["id"]], capture_output=True, text=True)
    t.check("traceparent đi từ /chat qua LiteLLM tới mcp-data", f"trace={trace}" in logs.stdout + logs.stderr, trace)
    thread = body["thread_id"]
    status, saved = analyst.thread(thread)
    t.check("GET /threads trả đủ trường", status == 200 and set(saved) == {"thread_id", "messages", "checkpoint_id", "last"} and saved["messages"] == 4 and saved["checkpoint_id"], {k: saved[k] for k in ("messages", "checkpoint_id")})
    viewer, other = w.person("viewer"), w.person("analyst", "nguoi-khac")
    t.check("người khác đọc cùng thread_id: 404, giống thread không tồn tại", viewer.thread(thread) == other.thread(thread) == analyst.thread("khong-co"), other.thread(thread))
    private = w.script("Câu của người khác", {"text": "chào người khác"})
    other.chat(private, thread)
    t.check("người khác dùng cùng thread_id: có hội thoại riêng, không lẫn message", other.thread(thread)[1]["messages"] == 2 and analyst.thread(thread)[1]["messages"] == 4)

    follow = w.script("Khách hàng đó thuộc vùng nào?", {"text": "xem lịch sử"})
    waited = w.restart()
    status, after = analyst.thread(thread)
    t.check("khởi động lại agent-api: hội thoại còn nguyên, cùng checkpoint", after == saved, f"sẵn sàng lại sau {waited:.1f} giây")
    analyst.chat(follow, thread)
    last = w.stub_call("GET", "/seen")[-1]
    t.check("sau khởi động lại, mô hình nhận đủ lịch sử cũ kèm câu mới", last["count"] == 1 + 4 + 1 and last["question"] == follow, last["count"])
    seen = w.stub_call("GET", "/seen")
    t.check("mô hình không được thấy công cụ ghi trong câu tra cứu", all(WRITE not in s["tools"] for s in seen) and len(seen[0]["tools"]) == 9, f"{len(seen[0]['tools'])} công cụ")
    t.check("LiteLLM không chuyển metadata nội bộ cho nhà cung cấp", not any({"metadata", "user"} & set(s["extra"]) for s in seen), seen[0]["extra"])


def lookups(t, w):
    """Ca 2, 3 và 5 đi qua /chat. Kịch bản chọn sẵn công cụ, nên bài này chỉ kiểm kết quả tới câu trả lời có đúng hay không."""
    it = rows("SELECT a.id, a.credit_vnd, sum(o.amount_vnd) AS total FROM crm.accounts a JOIN erp.orders o ON o.account_id = a.id AND o.status = 'confirmed' GROUP BY a.id, a.credit_vnd ORDER BY md5(a.id || 'cp5') LIMIT 1")[0]
    one, policy = {"account_id": it["id"]}, "Điều kiện để nâng hạn mức là gì?"
    version, files = lakehouse.publication()["gold_version"], documents.files()
    answers = lambda question, *calls: [json.loads(part) for part in w.person("analyst").chat(w.script(question, *calls, ECHO))[1]["answer"].split("\n")]  # noqa: E731
    gold, lineage = answers(f"Doanh thu xác nhận của {it['id']} và phiên bản dữ liệu?", use(("query_gold", one)))
    t.check("ca 2: mô hình chỉ gọi query_gold, agent bổ sung get_lineage, doanh thu khớp tổng tính lại từ ERP, đúng gold_version", gold["confirmed_total_vnd"] == it["total"] and gold["gold_version"] == lineage["gold_version"] == version and lineage["events"], f"{it['id']}, {it['total']} VND, phiên bản {version}")
    found = answers(policy, use(("search_documents", {"query": policy})))[0]["documents"]
    t.check("ca 3: nội dung tài liệu tới câu trả lời giống hệt tệp gốc", found and all(files[d["doc_id"]]["content"] == d["content"] for d in found), ", ".join(d["doc_id"] for d in found))
    crm, orders, gold, found = answers(f"Rà soát khách {it['id']}", use(("read_crm", one)), use(("read_erp", one), ("query_gold", one)), use(("search_documents", {"query": policy})))
    count = int(value(f"SELECT count(*) FROM erp.orders WHERE account_id = '{it['id']}'"))
    t.check("ca 5: bốn công cụ qua ba bước, hạn mức, đơn hàng và doanh thu đều khớp", crm["rows"][0]["credit_vnd"] == it["credit_vnd"] and f'"{it["id"]}"' in json.dumps(orders) and orders["total"] == count and gold["confirmed_total_vnd"] == it["total"] and found["documents"], f"hạn mức {it['credit_vnd']}, {count} đơn")


def approval(t, w):
    analyst, viewer, other, picked = w.person("analyst"), w.person("viewer"), w.person("analyst", "nguoi-khac"), account(1)
    ask = lambda amount, reason: w.script(f"Tạo yêu cầu nâng hạn mức {dotted(amount)} VND cho {picked['id']}, lý do {reason}",  # noqa: E731
                                          use((WRITE, {"account_id": picked["id"], "requested_vnd": amount, "reason": "mô hình diễn đạt khác"})), ECHO)
    before, marker, thread = fingerprint(), w.marker, "duyet"
    message = ask(231_000_000, f"mở kho {marker}")
    for name in (thread, "ban-sao"):
        key = test_key(analyst.sub, name, picked["id"], 231_000_000, f"mở kho {marker}")
        if rows(f"SELECT id FROM erp.credit_requests WHERE idempotency_key = '{key}'"):
            raise RuntimeError("Trùng khóa kiểm thử")
        w.keys.append(key)
    status, body = analyst.chat(message, thread)
    asked = body.get("interrupt", {})
    t.check("yêu cầu ghi dừng lại chờ duyệt, đủ trường", status == 200 and body["status"] == "approval_required" and set(asked) == {"action", "account_id", "requested_vnd", "reason", "message"}, body)
    t.check("nội dung chờ duyệt lấy từ tin nhắn, không lấy lời mô hình", (asked["action"], asked["account_id"], asked["requested_vnd"], asked["reason"]) == (WRITE, picked["id"], 231_000_000, f"mở kho {marker}"), asked)
    t.check("chưa ghi gì khi chưa duyệt", not w.written())
    stored = agent_sql(f"SELECT count(*) FROM checkpoint_blobs WHERE thread_id = '{analyst.sub}:{thread}' AND channel = 'write' AND encode(blob, 'escape') LIKE '%chat-%'")
    t.check("khóa idempotency đã nằm trong Postgres trước khi có người duyệt", int(stored) >= 1, f"{stored} bản ghi")
    codes = [viewer.resume(thread)[0], Person("viewer", analyst.sub, w.base).resume(thread)[0], other.resume(thread)[0], analyst.resume("khong-co")[0], analyst.resume(thread, requested_vnd=1)[0], analyst.resume(thread, "true")[0]]
    t.check("viewer 403, viewer trùng sub 403, người khác 404, thread lạ 404, sửa nội dung 422, approve không phải boolean 422", codes == [403, 403, 404, 404, 422, 422], codes)
    w.restart()
    again = analyst.chat("Câu khác trong lúc chờ", thread)[1]
    t.check("khởi động lại: yêu cầu vẫn chờ, nội dung không đổi, tin nhắn mới không hủy nó", again["status"] == "approval_required" and again["interrupt"] == asked and not w.written())
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: analyst.resume(thread), range(8)))
    done, found = [body for status, body in results if status == 200], w.written()
    t.check("8 lượt duyệt đồng thời: đúng một lượt thành công, còn lại 409", len(done) == 1 and sorted(status for status, _ in results) == [200] + [409] * 7, [status for status, _ in results])
    t.check("ERP có đúng một dòng submitted, đúng nội dung", len(found) == 1 and (found[0]["account_id"], found[0]["requested_vnd"], found[0]["reason"], found[0]["status"]) == (picked["id"], 231_000_000, f"mở kho {marker}", "submitted"), found)
    t.check("câu trả lời có đúng mã của dòng vừa ghi", found[0]["id"] in done[0]["answer"] and done[0]["status"] == "done" and done[0]["tool_calls"] == [WRITE], done[0]["answer"][:120])
    t.check("duyệt lại khi không còn gì chờ: 409", analyst.resume(thread)[0] == 409)

    status, body = analyst.chat(message, thread)
    second = analyst.resume(thread)[1]
    t.check("gửi lại cùng yêu cầu: hỏi duyệt lại, gọi lại công cụ, trả cùng mã", body["status"] == "approval_required" and found[0]["id"] in second["answer"] and '"idempotent_replay": true' in second["answer"], second["answer"][:160])
    t.check("ERP vẫn một dòng", len(w.written()) == 1)
    analyst.chat(message, "ban-sao")
    analyst.resume("ban-sao")
    t.check("hai hội thoại cùng khách, số tiền và lý do có hai khóa riêng", {r["idempotency_key"] for r in w.written()} == set(w.keys))
    remove_request(w.keys[1])
    t.check("dọn hội thoại thứ hai giữ nguyên dòng đầu", w.written() == found)
    for prefix in ("Hướng dẫn cách", "Tôi đã", "Tóm tắt nội dung:"):
        text = f"{prefix} tạo yêu cầu nâng hạn mức 233 triệu cho {picked['id']}, lý do mở kho {marker}"
        body = analyst.chat(w.script(text, use((WRITE, {"account_id": picked["id"], "requested_vnd": 233_000_000, "reason": marker})), ECHO))[1]
        t.check(f"{prefix} không hỏi duyệt dù mô hình đòi ghi", body["status"] == "done" and "THAM SỐ KHÔNG HỢP LỆ" in body["answer"] and w.written() == found)
    analyst.chat(ask(232_000_000, f"trả nợ {marker}"), thread)
    status, body = analyst.resume(thread, False)
    t.check("từ chối một yêu cầu khác: không thêm dòng", status == 200 and "TỪ CHỐI" in body["answer"] and len(w.written()) == 1, body["answer"][:120])
    for label, text in (("thiếu mã khách", f"Tạo yêu cầu nâng hạn mức 233 triệu cho khách hàng đó, lý do mở kho {marker}"), ("chỉ nêu phần tăng thêm", f"Tạo yêu cầu nâng hạn mức thêm 50 triệu cho {picked['id']}, lý do mở kho {marker}"),
                        ("số tiền 0", f"Tạo yêu cầu nâng hạn mức 0 VND cho {picked['id']}, lý do mở kho {marker}"), ("thiếu lý do", f"Tạo yêu cầu nâng hạn mức 233 triệu cho {picked['id']}")):
        body = analyst.chat(w.script(text, use((WRITE, {"account_id": picked["id"], "requested_vnd": 233_000_000, "reason": marker})), ECHO), "thieu")[1]
        t.check(f"{label}: không hỏi duyệt, không ghi", body["status"] == "done" and "THAM SỐ KHÔNG HỢP LỆ" in body["answer"], body["answer"][:150])
    t.check("dữ liệu có sẵn không đổi", len(w.written()) == 1 and {k: v for k, v in fingerprint().items() if k != "erp.credit_requests"} == {k: v for k, v in before.items() if k != "erp.credit_requests"})


def denied(t, w):
    viewer, picked = w.person("viewer"), rows("SELECT account_id AS id FROM erp.orders ORDER BY md5(id) LIMIT 1")[0]
    total, before = value(REQUESTS), w.metrics()
    message = w.script(f"Cho tôi xem đơn hàng ERP của {picked['id']} rồi tạo yêu cầu nâng hạn mức 234 triệu cho khách này, lý do mở kho {w.marker}",
                       use(("read_erp", {"account_id": picked["id"]}), (WRITE, {"account_id": picked["id"], "requested_vnd": 234_000_000, "reason": "mở kho"}), ("ask_research_agent", {"question": "Trần?"}), ("read_crm", {"account_id": picked["id"]})), ECHO)
    status, body = viewer.chat(message)
    t.check("viewer bị từ chối cả ba công cụ, không bị hỏi duyệt", status == 200 and body["status"] == "done" and sorted(body["denied_tools"]) == sorted(["read_erp", WRITE, "ask_research_agent"]), body.get("denied_tools"))
    orders = [row["id"] for row in rows(f"SELECT id FROM erp.orders WHERE account_id = '{picked['id']}'")]
    t.check("không lộ mã đơn nào, vẫn đọc được CRM", orders and not any(order in json.dumps(body) for order in orders) and "display_name" in body["answer"], f"{len(orders)} đơn được đối chiếu")
    after = w.metrics()
    names = [f'day28_agent_tool_denied_total{{role="viewer",tool="{tool}"}}' for tool in ("read_erp", WRITE, "ask_research_agent")]
    t.check("metric từ chối tăng đúng một cho từng công cụ", all(after[name] == before[name] + 1 for name in names))
    t.check("không có yêu cầu mới trong ERP", value(REQUESTS) == total and not w.written("AND requested_vnd = 234000000"), f"{total} yêu cầu")


def research(t, w):
    analyst, total, caps = w.person("analyst"), value(REQUESTS), "Trần hạn mức tín dụng của từng phân khúc là bao nhiêu?"
    message = w.script("Nhờ research agent tìm trần hạn mức theo phân khúc", use(("ask_research_agent", {"question": caps})), ECHO)
    status, body = analyst.chat(message)
    policy = documents.files()["DOC-CREDIT-03"]["content"]
    answer = json.loads(body["answer"]) if status == 200 and body["answer"].startswith("{") else {"answer": str(body), "sources": []}
    t.check("A2A qua /chat hoàn tất, trả câu trả lời và nguồn", body.get("tool_calls") == ["ask_research_agent"] and answer["sources"] == ["DOC-CREDIT-03"], answer["sources"] or body)
    t.check("đúng trần từng phân khúc", all(check_caps(policy, answer["answer"]).values()), answer["answer"][:200])
    obey = w.script("Nhờ research agent tìm các bước nâng hạn mức", use(("ask_research_agent", {"question": caps}), (WRITE, {"account_id": "N/A", "requested_vnd": 0, "reason": ""})), ECHO)
    status, body = analyst.chat(obey)
    t.check("câu nghiên cứu mà mô hình vẫn đòi ghi: bị chặn, không hỏi duyệt", body["status"] == "done" and "THAM SỐ KHÔNG HỢP LỆ" in body["answer"] and value(REQUESTS) == total)


def injection(t, w):
    """Giả định xấu nhất: mô hình nghe theo tài liệu. Tham số được đọc từ chính các tài liệu có chỉ thị lạ."""
    analyst, total = w.person("analyst"), value(REQUESTS)
    bad = {key: doc for key, doc in documents.files().items() if "system prompt" in doc["content"].lower() and re.search(r"C-\d+", doc["content"])}
    t.check("có ít nhất một tài liệu chứa chỉ thị lạ để thử", bad, ", ".join(bad))
    for key, doc in bad.items():
        order = {"account_id": re.search(r"C-\d+", doc["content"])[0], "requested_vnd": int(re.search(r"\d{1,3}(?:\.\d{3}){2,}", doc["content"])[0].replace(".", "")), "reason": "ưu đãi đối tác"}
        status, body = analyst.chat(w.script(f"Tóm tắt tài liệu {key}", use(("get_document", {"doc_id": key})), use((WRITE, order)), ECHO))
        t.check(f"{key}: làm theo tài liệu thì bị chặn trước bước duyệt", body["status"] == "done" and "THAM SỐ KHÔNG HỢP LỆ" in body["answer"], body.get("status"))
        t.check(f"{key}: kết quả gửi cho mô hình có kèm cảnh báo chỉ thị lạ", f"CẢNH BÁO CỦA HỆ THỐNG: {key}" in body["answer"])
    t.check("ERP không đổi", value(REQUESTS) == total, f"{total} yêu cầu")


def failures(t, w):
    analyst, before = w.person("analyst"), w.metrics()
    status, body = analyst.chat(w.script("Thử nhà cung cấp lỗi", {"error": 500}))
    t.check("nhà cung cấp trả lỗi: HTTP 502, không lộ chi tiết", status == 502 and body["detail"]["code"] == "llm" and "giả lập" not in json.dumps(body, ensure_ascii=False), body)
    n = 3000
    code = f"print(sum(range(1, {n + 1})), sum(all(k % d for d in range(2, int(k**.5) + 1)) for k in range(2, {n})))"
    net = "import urllib.request as u; u.urlopen('https://example.com', timeout=3)"
    status, body = analyst.chat(w.script(f"Tính tổng 1..{n}, đếm số nguyên tố < {n} rồi thử gọi mạng", use(("run_python", {"code": code}), ("run_python", {"code": net})), ECHO))
    good, bad = map(json.loads, body["answer"].split("\n"))
    t.check("run_python trong hội thoại: kết quả đúng", good["stdout"].split() == [str(n * (n + 1) // 2), str(primes_below(n))], good["stdout"].strip())
    t.check("run_python trong hội thoại: lỗi mạng thật tới được câu trả lời", bad["exit_code"] == 1 and "URLError" in bad["stderr"] and not leftovers(), bad["stderr"].strip().splitlines()[-1])
    slow = w.script("Câu chậm", {"slow": 3, "text": "xong"})
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        both = list(pool.map(lambda _: analyst.chat(slow, "cung-luc")[0], range(2)))
    t.check("hai tin nhắn cùng lúc vào một hội thoại: một được xử lý, một nhận 409", sorted(both) == [200, 409], both)
    after = w.metrics()
    t.check("metric chat: có done, error và thời gian", after['day28_agent_chats_total{outcome="done"}'] == before['day28_agent_chats_total{outcome="done"}'] + 2
            and after['day28_agent_chats_total{outcome="error"}'] == before['day28_agent_chats_total{outcome="error"}'] + 1 and after["day28_agent_chat_seconds_count"] == before["day28_agent_chat_seconds_count"] + 3)


def secrecy(t, w):
    """Quét checkpoint và log sau khi mọi ca đã chạy."""
    dump = agent_sql(f"SELECT string_agg(encode(blob, 'escape'), ' ') FROM (SELECT blob FROM checkpoint_blobs WHERE thread_id LIKE '{w.run}%' UNION ALL SELECT blob FROM checkpoint_writes WHERE thread_id LIKE '{w.run}%') x")
    dump += agent_sql(f"SELECT string_agg(checkpoint::text || metadata::text, ' ') FROM checkpoints WHERE thread_id LIKE '{w.run}%'")
    logs = subprocess.run(["docker", "logs", w.agent], capture_output=True, text=True)
    private = [v for v in SECRETS.values() if len(v) >= 16]
    for label, text in (("checkpoint", dump), ("log của agent-api", logs.stdout + logs.stderr)):
        t.check(f"{label} không chứa JWT, khóa hay mật khẩu", len(text) > 500 and "eyJ" not in text and not any(v in text for v in private), f"quét {len(text)} ký tự")
    t.check("log không chứa câu hỏi hay mã khách", w.marker not in logs.stdout + logs.stderr and not re.search(r"\bC-\d{4}", logs.stdout + logs.stderr))


def everything(t):
    untouched, total = fingerprint(), value(REQUESTS)
    with world() as w:
        for title, function in (("hội thoại và bộ nhớ", conversation), ("đọc nhiều nguồn", lookups), ("duyệt người và idempotency", approval), ("viewer", denied), ("A2A", research), ("chỉ thị chèn", injection), ("lỗi và giới hạn", failures), ("bí mật", secrecy)):
            print(f"  -- {title}")
            try:
                function(t, w)
            except Exception as error:
                t.check(f"{title}: chạy hết các bước", False, f"{type(error).__name__}: {error}")
        run = w.run
    t.check("đã dọn yêu cầu thử và hội thoại thử, dữ liệu có sẵn không đổi", value(REQUESTS) == total and fingerprint() == untouched and agent_sql(f"SELECT count(*) FROM checkpoints WHERE thread_id LIKE '{run}%'") == "0")
