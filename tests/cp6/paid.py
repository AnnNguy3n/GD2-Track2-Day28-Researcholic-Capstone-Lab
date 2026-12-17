"""MỘT lượt /chat chỉ đọc bằng mô hình thật, để đo chi phí thật đi tới Prometheus và Langfuse. Không nằm trong make test."""
import hashlib
import math
import re
import time

from obs import Person, SECRETS, cp5, rows, scalar, simulated, traces, unique, value, wait_for
from postgres import role_sql

LIMIT = 0.02  # Ngưỡng kiểm thử USD, không phải hạn mức cứng của nhà cung cấp.
SPEND = 'sum(litellm_spend_metric_total{job="litellm",api_key_alias="agent-api"})'
BUDGET = 'min(litellm_remaining_api_key_budget_metric{job="litellm",api_key_alias="agent-api"})'


def valid(amount):
    return type(amount) in (int, float) and math.isfinite(amount) and amount >= 0


def remaining():
    """Khi Prometheus chưa có mẫu, đọc ngân sách đúng key trong sổ LiteLLM."""
    left = scalar(BUDGET)
    if left is not None:
        return left if valid(left) else None
    key = SECRETS.get("LITELLM_KEY_AGENT_API")
    if not key:
        return None
    digest = hashlib.sha256(key.encode()).hexdigest()
    sql = f"""SELECT max_budget - spend FROM "LiteLLM_VerificationToken"
              WHERE key_alias = 'agent-api' AND token = '{digest}' AND spend >= 0"""
    result = role_sql("litellm", "litellm", sql)
    if result.returncode:
        return None
    try:
        left = float(result.stdout.strip())
    except ValueError:
        return None
    return left if valid(left) else None


def baseline(person, account):
    before = scalar(SPEND)
    if before is None:
        # Một lần gọi MCP chỉ đọc để LiteLLM xuất chuỗi của key mới mà không cần chat.
        if person.tool("read_crm", account_id=account)[0] != 200:
            return None
        sample, _ = wait_for(lambda: (v,) if (v := scalar(SPEND)) is not None else None, 30, 2)
        before = sample[0] if sample else None
    return before if valid(before) else None


def complete(session):
    """Các trace của lượt khi đã ghi đủ, nếu chưa thì None. Langfuse ghi dần từng span, đọc sớm thì tổng chi phí bị thiếu.
    Đủ là: span gốc đã đóng, bước cuối là CHAT trả lời sau khi dùng công cụ, và mỗi CHAT có một trace litellm-acompletion."""
    found = traces(session)
    if sum(x["name"] == "agent-chat" for x in found) != 1:
        return None
    steps = [o for x in found if x["name"] == "agent-chat" for o in x["observations"]]
    root = next((o for o in steps if o["name"] == "agent-chat" and o.get("endTime") and o.get("output")), None)
    names = [o["name"] for o in steps if o["name"] != "agent-chat"]
    if not root or not names or names[-1] != "CHAT" or sum(n.startswith("TOOL ") for n in names) < len(root["output"]["tool_calls"]):
        return None
    models = [x for x in found if x["name"] == "litellm-acompletion"]
    if len(models) != names.count("CHAT"):
        return None
    if not all(valid(x.get("totalCost")) and any(o.get("endTime") for o in x.get("observations", [])) for x in models):
        return None
    return models


def measured(session, before, finished):
    """Đợi cả hai nguồn cập nhật. Một mẫu 0 thực khác với việc thiếu mẫu."""
    models = complete(session)
    if not models:
        return None
    # Đợi một lần scrape mới sau khi chat kết thúc, kể cả khi chi phí bằng 0.
    sampled = scalar('min(timestamp(litellm_spend_metric_total{job="litellm",api_key_alias="agent-api"}))')
    if not valid(sampled) or sampled < finished:
        return None
    after = scalar(SPEND)
    if not valid(after) or after < before:
        return None
    cost = sum(x["totalCost"] for x in models)
    spent = after - before
    if (spent == 0) != (cost == 0) or abs(spent - cost) > max(1e-6, 0.02 * cost):
        return None
    return spent, cost


def one_turn(t):
    """Trần của một lượt nằm trong agent-api: 8 lần gọi mô hình, 4000 token ra mỗi lần, 180 giây. Không tự gọi lại khi lỗi."""
    if simulated():
        return t.skip("lượt chat thật", "hệ đang nối mô hình mô phỏng")
    account, credit = rows("SELECT id, credit_vnd FROM crm.accounts ORDER BY md5(id || 'cp6') LIMIT 1")[0].values()
    run, requests = unique("cp6-live"), value(cp5.REQUESTS)
    person, thread = Person("viewer", run), "mot-luot"
    left = remaining()
    if not t.check(f"ngân sách agent-api còn ít nhất {LIMIT} USD", valid(left) and left >= LIMIT,
                   "không xác minh được" if left is None else f"còn {left:.4f} USD"):
        return
    before = baseline(person, account)
    if not t.check("có số đo chi phí agent-api trước lượt chat", valid(before)):
        return
    started = time.monotonic()
    status, body = person.chat(f"Hạn mức tín dụng của {account} là bao nhiêu? Trả lời một câu.", thread)
    t.check("/chat trả lời và có gọi read_crm", status == 200 and "read_crm" in body.get("tool_calls", []), f"HTTP {status}, {time.monotonic() - started:.1f} giây, {body.get('tool_calls')}")
    t.check("câu trả lời có đúng hạn mức trong PostgreSQL", str(credit) in re.sub(r"(?<=\d)[., ](?=\d{3})", "", body.get("answer") or ""), f"{credit}")
    t.check("không ghi gì vào ERP", value(cp5.REQUESTS) == requests)
    finished = time.time()
    result, waited = wait_for(lambda: measured(f"{run}:{thread}", before, finished), 90, 3)
    if not t.check("đủ trace CHAT và LiteLLM, chi phí hai bên khớp", result, f"chờ {waited:.1f} giây"):
        return
    spent, cost = result
    t.check(f"cả hai số đo dưới {LIMIT} USD", max(spent, cost) < LIMIT,
            f"Prometheus {spent:.9f} USD, Langfuse {cost:.9f} USD")
