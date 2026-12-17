"""Lưu lượng thật qua agent-api, rồi đối chiếu cùng một lượt ở ba nơi: Prometheus, Grafana và Langfuse.

Các lượt /chat chỉ chạy khi nhà cung cấp mô hình đang là bản mô phỏng (tests/cp6/compose.simulated.yaml), để test mặc định không bao giờ tốn phí.
Mọi yêu cầu nâng hạn mức ở đây đều bị từ chối ở bước duyệt, nên ERP không đổi."""
import json
import re
import subprocess
import time

from obs import Person, SECRETS, clickhouse, docker_exec, finite, forget, http, langfuse, logs, panel_values, panels, query, rows, scalar, script, simulated, traces, unique, use, value, wait_for
from obs import cp5
from postgres import admin_sql

WRITE, ECHO = "create_credit_request", {"echo": True}
SCRAPE = 12  # giây, một chu kỳ đọc cộng khoảng đệm


class Turn:
    def __init__(self, title, person, thread, status, body, trace):
        self.title, self.person, self.thread, self.status, self.body, self.trace = title, person, thread, status, body, trace
        self.session = f"{person.sub}:{thread}"


def tools(t):
    """Không cần mô hình: công cụ, từ chối và sandbox qua /tools/call, rồi so số trên Prometheus với số lời gọi đã gửi."""
    run = unique("cp6-test")
    analyst, viewer = Person("analyst", run), Person("viewer", f"{run}-v")
    account = rows("SELECT id FROM crm.accounts ORDER BY md5(id || 'cp6') LIMIT 1")[0]["id"]
    watched = {'day28_agent_tool_calls_total{tool="read_crm",outcome="ok"}': 2, 'day28_agent_tool_calls_total{tool="run_python",outcome="ok"}': 2,
               'day28_agent_tool_denied_total{job="agent-api",tool="read_erp",role="viewer"}': 3, 'day28_sandbox_runs_total{outcome="ok"}': 1, 'day28_sandbox_runs_total{outcome="error"}': 1}
    time.sleep(SCRAPE)
    before = {name: scalar(f"sum({name})") for name in watched}
    codes = [analyst.tool("read_crm", account_id=account)[0], viewer.tool("read_crm", account_id=account)[0], *(viewer.tool("read_erp", account_id=account)[0] for _ in range(3)),
             analyst.tool("run_python", code="print(sum(range(101)))")[0], analyst.tool("run_python", code="raise SystemExit(3)")[0]]
    t.check("hai lời gọi đọc, ba lần bị từ chối, hai lượt sandbox", codes == [200, 200, 403, 403, 403, 200, 200], codes)
    time.sleep(SCRAPE)
    for name, wanted in watched.items():
        after = scalar(f"sum({name})")
        t.check(f"Prometheus thấy đúng {wanted}: {name}", after == before[name] + wanted, f"{before[name]:.0f} lên {after:.0f}")


def questions(run):
    """(tiêu đề, vai trò, câu hỏi, các bước). Mã khách và tài liệu đọc từ dữ liệu đang có."""
    one = {"account_id": rows("SELECT account_id AS id FROM erp.orders WHERE status = 'confirmed' ORDER BY md5(id) LIMIT 1")[0]["id"]}
    policy, mark = {"query": "Điều kiện để nâng hạn mức là gì?"}, f"câu riêng tư {run}"
    yield "tra cứu CRM", "viewer", f"Hạn mức của {one['account_id']}? {mark}", [use(("read_crm", one)), ECHO]
    yield "đơn hàng và doanh thu", "analyst", f"Đơn hàng và doanh thu của {one['account_id']}, lấy từ nguồn nào? {mark}", [use(("read_erp", one), ("query_gold", one)), ECHO]
    yield "tài liệu", "viewer", f"Điều kiện nâng hạn mức? {mark}", [use(("search_documents", policy)), ECHO]
    yield "sandbox", "analyst", f"Tính tổng 1..100 {mark}", [use(("run_python", {"code": "print(sum(range(101)))"})), ECHO]
    yield "sandbox báo lỗi", "analyst", f"Chia cho 0 {mark}", [use(("run_python", {"code": "print(1/0)"})), ECHO]
    yield "viewer bị từ chối", "viewer", f"Cho xem đơn hàng ERP {mark}", [use(("read_erp", one)), ECHO]
    yield "research agent", "analyst", f"Nhờ research agent tìm trần hạn mức {mark}", [use(("ask_research_agent", {"question": "Trần hạn mức tín dụng của từng phân khúc là bao nhiêu?"})), ECHO]
    yield "câu chậm", "analyst", f"Câu chậm {mark}", [{"slow": 3, "text": "xong"}]
    yield "chờ duyệt", "analyst", f"Tạo yêu cầu nâng hạn mức 250 triệu VND cho {one['account_id']}, lý do {mark}", [use((WRITE, one | {"requested_vnd": 250_000_000, "reason": "x"})), ECHO]


def chats(run):
    """Gửi mọi câu hỏi, cộng lượt từ chối duyệt và hai lượt nữa trong cùng một hội thoại."""
    made = []

    def send(title, person, thread, call):
        trace = f"{time.time_ns():032x}"
        status, body = call({"traceparent": f"00-{trace}-{'6' * 16}-01"})
        made.append(Turn(title, person, thread, status, body, trace))

    for index, (title, role, message, steps) in enumerate(questions(run)):
        person, thread = Person(role, f"{run}-{role}"), f"t{index}"
        script(message, *steps)
        send(title, person, thread, lambda h: person.chat(message, thread, **h))
        if title == "chờ duyệt":
            send("từ chối duyệt", person, thread, lambda h: person.call("POST", "/chat/resume", {"thread_id": thread, "approve": False}, **h))
        if title == "tra cứu CRM":
            for step in ("Câu hỏi tiếp", "Câu hỏi cuối"):
                follow = script(f"{step} {run}", {"text": "dựa vào lịch sử"})
                send(step.lower(), person, thread, lambda h: person.chat(follow, thread, **h))
    return made


def expected_spans(turn):
    """Tên các bước con phải có, theo câu trả lời của /chat. Công cụ bị từ chối không chạy nên không có TOOL."""
    body = turn.body
    if turn.title == "từ chối duyệt":
        return ["CHAT"], []  # công cụ ghi không chạy, mô hình chỉ được gọi để báo lại
    ran = [f"TOOL {name}" for name in body["tool_calls"] if name not in body["denied_tools"] and body["status"] == "done"]
    return ["CHAT"] * (1 + bool(body["tool_calls"] and body["status"] == "done")), ran


def check_traces(t, made):
    sessions = {}
    for turn in made:
        sessions.setdefault(turn.session, []).append(turn)
    wanted = sum(len(expected_spans(turn)[0]) + 1 for turn in made)

    def arrived():
        found = {session: traces(session) for session in sessions}
        return found if sum(map(len, found.values())) >= wanted else None
    found, waited = wait_for(arrived, 90, 3)
    if not t.check("mọi trace đã qua hàng đợi và đọc được từ API Langfuse", found, f"{wanted} trace sau {waited:.0f} giây"):
        return []
    models = []
    for session, turns in sessions.items():
        agent = [x for x in found[session] if x["name"] == "agent-chat"]
        model = [x for x in found[session] if x["name"] == "litellm-acompletion"]
        models += model
        t.check(f"{session.split(':')[1]} ({', '.join(x.title for x in turns)}): mỗi lượt đúng một trace agent-chat, đúng mã của traceparent", [x["id"] for x in agent] == [x.trace for x in turns], f"{len(agent)} trace")
        calls = 0
        for turn, trace in zip(turns, agent):
            spans = [o for o in trace["observations"] if o["name"] != "agent-chat"]
            root = next(o for o in trace["observations"] if o["name"] == "agent-chat")
            chat, tool = expected_spans(turn)
            names = [o["name"] for o in spans]
            calls += len(chat)
            t.check(f"  {turn.title}: đúng các bước con, không thừa không thiếu", [n for n in names if n == "CHAT"] == chat and sorted(n for n in names if n != "CHAT") == sorted(tool)
                    and {o["parentObservationId"] for o in spans} == {root["id"]}, ", ".join(names))
            inside = all(root["startTime"] <= o["startTime"] and o["endTime"] <= root["endTime"] for o in spans)
            t.check(f"  {turn.title}: kết quả và người dùng đúng, các bước nằm trong thời gian của lượt", inside and trace["userId"] == turn.person.sub and root["output"]["status"] == turn.body["status"]
                    and root["output"]["denied_tools"] == turn.body["denied_tools"], f"{root['output']['status']}, {root['output']['ms']} ms")
            linked = {o["input"]["litellm_trace_id"]: o["id"] for o in spans if o["name"] == "CHAT"}
            back = {x["id"]: x["metadata"].get("agent_span_id") for x in model if x["metadata"].get("agent_trace_id") == trace["id"]}
            t.check(f"  {turn.title}: trace của LiteLLM và CHAT trỏ đúng về nhau", linked == back, f"{len(linked)} cặp")
        t.check(f"{session.split(':')[1]}: mỗi CHAT có đúng một trace litellm-acompletion riêng, cùng session", len(model) == calls, f"{len(model)} trace")
    return models


def conversation(t):
    if not simulated():
        return t.skip("trace và metric của hội thoại", "hệ đang nối mô hình thật. Dựng project riêng theo tests/cp6/compose.simulated.yaml để kiểm miễn phí")
    run, requests, started = unique("cp6-chat"), value(cp5.REQUESTS), time.time()
    time.sleep(SCRAPE)
    names = ("sum(day28_agent_chats_total)", "sum(day28_agent_chat_seconds_count)", 'sum(litellm_input_tokens_metric_total{requested_model="llm"})', 'sum(litellm_output_tokens_metric_total{requested_model="llm"})')
    before = [scalar(name) or 0 for name in names]
    try:
        made = chats(run)
        wrong = [f"{x.title}: {x.status} {x.body}" for x in made if x.status != 200]
        t.check(f"{len(made)} lượt chat và duyệt qua HTTP đều trả 200", not wrong, "; ".join(wrong)[:300] or ", ".join(x.title for x in made))
        t.check("lượt chờ duyệt rồi bị từ chối không ghi gì vào ERP", value(cp5.REQUESTS) == requests, f"{requests} yêu cầu")
        models = check_traces(t, made)
        time.sleep(SCRAPE)
        after = [scalar(name) or 0 for name in names]
        t.check("Prometheus đếm đúng số lượt, histogram cũng vậy", [after[i] - before[i] for i in (0, 1)] == [len(made)] * 2, f"tăng {after[0] - before[0]:.0f}")
        usage = [sum(o["usage"][side] or 0 for x in models for o in x["observations"]) for side in ("input", "output")]
        # research-agent cũng gọi llm nhưng không thuộc hội thoại nào, nên Prometheus thấy nhiều hơn phần của agent-api.
        mine = [scalar(f'sum(litellm_{side}_tokens_metric_total{{requested_model="llm"}})') - before[i] for i, side in ((2, "input"), (3, "output"))]
        t.check("token của trace LiteLLM có trong số đếm của Prometheus", all(0 < u <= m for u, m in zip(usage, mine)), f"trace {usage}, Prometheus tăng {mine}")
        slo(t)
        privacy(t, run, int(started))
    finally:
        forget(run)


def cdc(t):
    """Đổi hạn mức của một khách ở nguồn để Gold công bố bản mới, rồi trả lại giá trị cũ. Hệ mới dựng chưa có thay đổi nào nên chưa có CDC delay."""
    before = scalar("max(day28_pipeline_gold_version)")
    key = rows("SELECT id FROM crm.accounts ORDER BY md5(id || 'cdc') LIMIT 1")[0]["id"]
    bump = lambda step: admin_sql("capstone", f"UPDATE crm.accounts SET credit_vnd = credit_vnd + ({step}) WHERE id = '{key}'").check_returncode()  # noqa: E731
    bump(1_000_000)
    try:
        version, waited = wait_for(lambda: (lambda v: v if v and v > before else None)(scalar("max(day28_pipeline_gold_version)")), 240, 3)
    finally:
        bump(-1_000_000)
    delay = scalar("max(day28_pipeline_cdc_delay_seconds)")
    t.check("đổi một dòng ở PostgreSQL: Prometheus thấy phiên bản Gold mới và CDC delay", version and delay and delay < 240, f"phiên bản {before:.0f} lên {version or 0:.0f} sau {waited:.0f} giây, CDC delay {delay or 0:.1f} giây")
    back = wait_for(lambda: (scalar("max(day28_pipeline_gold_version)") or 0) > (version or before), 240, 3)[0]
    t.check("đã trả lại giá trị cũ và Gold công bố lại", back)


def slo(t):
    """So recording rule với phép tính độc lập trên số đếm thô."""
    good, total = (scalar(f"sum(round(increase(day28_agent_chats_total{{{where}}}[1h])))") or 0 for where in ('outcome=~"done|approval_required"', ""))
    recorded = wait_for(lambda: scalar("day28:availability_1h"), 15, 2)[0]
    t.check("availability_1h khớp số lượt thô", recorded is not None and abs(recorded - good / total) < 0.005, f"{recorded:.4f}, {good:.0f}/{total:.0f} lượt")
    p95 = scalar("day28:latency_p95_5m")
    raw = scalar("histogram_quantile(0.95, sum by (le) (increase(day28_agent_chat_seconds_bucket[5m])))")
    t.check("latency_p95_5m có giá trị và khớp histogram", p95 and abs(p95 - raw) / raw < 0.1, f"{p95:.2f} giây")


def privacy(t, run, since):
    """Quét mọi nơi Langfuse lưu dữ liệu của lượt kiểm này: ClickHouse và tệp sự kiện gốc trong MinIO."""
    dump = clickhouse(f"SELECT toString(tuple(*)) FROM traces WHERE timestamp > toDateTime({since}) UNION ALL SELECT toString(tuple(*)) FROM observations WHERE start_time > toDateTime({since})")
    raw = docker_exec("minio", "sh", "-c", 'export MC_HOST_l="http://day28-admin:$MINIO_ROOT_PASSWORD@127.0.0.1:9000"; mc find l/langfuse --newer-than "$AGE" --exec "mc cat {}"', env={"AGE": f"{int(time.time() - since)}s"}, timeout=180).stdout
    private = [v for k, v in SECRETS.items() if len(v) >= 16 and k != "LANGFUSE_PUBLIC_KEY"]  # public key không phải bí mật, SDK gửi kèm để định danh project
    for label, text in (("ClickHouse", dump), ("tệp sự kiện trong MinIO", raw)):
        t.check(f"{label}: không có JWT, khóa hay mật khẩu", len(text) > 1000 and not re.search(r"eyJ[A-Za-z0-9_-]{10}", text) and not any(v in text for v in private), f"quét {len(text)} ký tự")
        t.check(f"{label}: không có câu hỏi, mã khách hay lời nhắc hệ thống", f"câu riêng tư {run}" not in text and "c\\u00e2u ri\\u00eang" not in text and not re.search(r"\bC-\d{4}", text) and "NGUỒN SỰ THẬT" not in text)
    text = logs("agent-api") + logs("litellm")
    t.check("log của agent-api và LiteLLM không có bí mật hay câu hỏi", not any(v in text for v in private) and f"câu riêng tư {run}" not in text)


def dashboard(t):
    """Sau khi có lưu lượng, từng panel phải có số hữu hạn, không có panel nào trống."""
    # Chỉ các panel cần lượt chat mới có thể trống khi hệ thật chưa có lưu lượng.
    stub = simulated()
    idle = not stub and scalar("sum(increase(day28_agent_chats_total[30m]))") == 0
    filled = set()
    for panel in panels():
        values, errors = panel_values(panel, 30)
        numbers = {name: finite(v) for name, v in values.items()}
        bad = [name for name, v in values.items() if len(numbers[name]) != len(v)]
        shown = ", ".join(f"{name}={v[-1]:.6g}" for name, v in list(numbers.items())[:6] if v)
        ok = not errors and any(numbers.values()) and not bad
        needs_chat = panel["id"] in {4, 6, 11, 13, 14}  # availability, phí, p95, token, phí theo key
        if idle and needs_chat and not errors and not bad and not any(numbers.values()):
            t.skip(f"panel {panel['title']}", "không có lượt chat trong 30 phút, không tự gọi mô hình thật")
            continue
        if t.check(f"panel {panel['title']}", ok, errors or bad or shown or "không có dữ liệu"):
            filled.add(panel["id"])
    t.check("ít nhất 12 panel khác nhau có dữ liệu hợp lệ", len(filled) >= 12, len(filled))
