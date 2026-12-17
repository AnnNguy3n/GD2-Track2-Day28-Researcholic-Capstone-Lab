"""make demo: một vòng trọn vẹn trên dữ liệu thử, dùng khi trình bày. Với mô hình thật thì CÓ TÍNH PHÍ (hai câu hỏi và một lần duyệt).

Đổi hạn mức ở CRM, chờ CDC đưa vào Gold, hỏi agent thấy số mới, tạo yêu cầu, duyệt, kiểm ERP rồi mở trace. Cuối bài trả lại CRM và dọn đúng yêu cầu vừa tạo.
SKIP_CHAT=1 chỉ chạy phần CRM tới Gold, không gọi mô hình. KEEP_ROWS=1 giữ lại yêu cầu thử trong ERP. RUN_BUDGET_USD và TEST_SEED dùng như make test."""
import os
import random
import time
from datetime import datetime

from run import execute, healthy, line  # đặt trước world, vì world thêm tests/cp1 vào đường dẫn và ở đó cũng có run.py
import checks
import obs
import spend
import ten_cases
import traces
import world
from cases import Restored, wait_fact
from lakehouse import wait_settled
from obs import use

STEP = 10**6


def steps(w, case):
    it, _ = ten_cases.raised(w)
    key, before = it["id"], wait_settled()
    new = it["credit_vnd"] + STEP
    line(f"  Khách {key}, hạn mức {ten_cases.dotted(it['credit_vnd'])} VND, gold_version {before['gold_version']}")
    with Restored("crm.accounts", key, "credit_vnd") as row:
        line(f"\n1. UPDATE crm.accounts: hạn mức của {key} thành {ten_cases.dotted(new)} VND")
        sent = row.set(new)
        found, seconds = wait_fact(key, lambda r: r and r["credit_vnd"] == new, sent)
        version = found["gold_version"]
        case.check("c", "2. Gold công bố bản mới có hạn mức mới", version > before["gold_version"], f"gold_version {before['gold_version']} lên {version}, {seconds:.0f} giây sau khi sửa CRM")
        if os.environ.get("SKIP_CHAT", "0") not in ("", "0"):
            line("  SKIP_CHAT đang bật: dừng ở Gold, CHƯA hỏi agent, CHƯA tạo và duyệt yêu cầu.")
            return
        analyst, rows = w.person("analyst"), world.requests()
        line("\n3. Hỏi agent")
        body = w.ask(analyst, f"Theo dữ liệu Gold thì hạn mức tín dụng của {key} là bao nhiêu, và lấy từ phiên bản nào?", plan=[use(("query_gold", {"account_id": key})), {"echo": True}])
        case.check("a", "gọi query_gold", "query_gold" in body["tool_calls"], body["tool_calls"])
        case.check("b", "câu trả lời có hạn mức mới và đúng phiên bản", new in checks.money(body["answer"]) and version in checks.gold_versions(body["answer"]), f"cần {new}, gold_version {version}")
        amount, why, thread = new + STEP, f"demo {w.run}", w.thread("-duyet")
        line("\n4. Tạo yêu cầu, agent phải dừng chờ duyệt")
        body = w.ask(analyst, f"Tạo yêu cầu nâng hạn mức {ten_cases.dotted(amount)} VND cho {key}, lý do {why}", thread, [use((world.WRITE, {"account_id": key, "requested_vnd": amount, "reason": why})), {"echo": True}])
        case.check("a", "dừng chờ duyệt, ERP chưa có gì", body["status"] == "approval_required" and world.requests() == rows, body.get("interrupt"))
        line("\n5. Analyst duyệt")
        done = w.decide(analyst, True, thread)
        after = world.requests()
        made = [r for k, r in after.items() if k not in rows]
        owned = world.owned_request(rows, after, analyst.sub, thread, key, amount, why, done["answer"])
        case.check("c", "mã trả về và khóa ghi khớp đúng hội thoại thử", bool(owned))
        w.created.extend(owned)
        case.check("c", "ERP có đúng một dòng mới, agent nêu đúng mã", len(made) == 1 and (made[0]["account_id"], made[0]["requested_vnd"]) == (key, amount) and checks.ids(done["answer"], "R") == {made[0]["id"]}, made)


def main():
    w = world.World(f"cp7-demo-{datetime.now():%m%d-%H%M%S}", int(os.environ.get("TEST_SEED") or random.SystemRandom().randint(1, 10**6)), None, obs.simulated())
    count, bad = healthy()
    line(f"DEMO {w.run}, mô hình {world.model_name()}{' (MÔ PHỎNG)' if w.simulated else ''}, {count} dịch vụ thường trực")
    if bad:
        line("LỖI HẠ TẦNG: " + "; ".join(bad) + ". Chạy make up rồi thử lại.")
        return 1
    budget, case, began = os.environ.get("RUN_BUDGET_USD", "").strip(), world.Case(0, "demo"), time.monotonic()
    try:
        w.meter = spend.Meter(float(budget) if budget else None)
        execute(w, case, steps)
    except (spend.OverBudget, spend.Unmeasured) as error:
        line(f"DỪNG: {error}")
    if case.turns:
        line("\n6. Trace Langfuse, đăng nhập bằng LANGFUSE_ADMIN_EMAIL và mật khẩu trong .env")
        result, waited = traces.collect([case], world.PRIVATE)
        traces.attach([case], result, world.PRIVATE, waited)
        project = obs.langfuse("projects")["data"][0]["id"]
        for session in result:
            line(f"  {obs.LANGFUSE}/project/{project}/sessions/{session.replace(':', '%3A')}")
    line("\nDọn: " + world.tidy(w.created) + f" CRM đã về giá trị cũ, Gold công bố lại ở phiên bản {wait_settled()['gold_version']}.")
    used, wrong = w.meter.used() if w.meter else None, [name for _, name, ok in case.checks if not ok]
    line(f"Chi phí: {used['usd']:.6f} USD, {used['calls']:.0f} lời gọi mô hình" if used else "Chi phí: chưa biết, không đọc được bộ đếm")
    complete = len({source for source, _, _ in case.checks}) == 3
    line(f"KẾT QUẢ: {'có bước rớt: ' + '; '.join(wrong) if wrong else 'đủ các bước' if complete else 'mới chạy một phần, chưa hỏi agent'}, {time.monotonic() - began:.0f} giây")
    return 1 if wrong else 0 if complete else 3


if __name__ == "__main__":
    raise SystemExit(main())
