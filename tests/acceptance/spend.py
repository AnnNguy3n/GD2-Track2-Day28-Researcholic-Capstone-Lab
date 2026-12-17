"""Chi phí mô hình của một lượt nghiệm thu, tính cả agent-api và research-agent.

Trong lúc chạy đọc thẳng bộ đếm ở /metrics/ của LiteLLM, vì sổ chi tiêu trong PostgreSQL được ghi theo lô nên chậm tới khoảng một phút.
Cuối lượt mới đối soát với sổ đó. Thiếu số liệu là None, không bao giờ coi là 0."""
import json
import math
import re

from obs import SECRETS, http, wait_for
from postgres import role_sql

LITELLM = "http://127.0.0.1:28108"
KEYS = ("agent-api", "research-agent")
SERIES = {"calls": "litellm_requests_metric_total", "input": "litellm_input_tokens_metric_total", "output": "litellm_output_tokens_metric_total", "usd": "litellm_spend_metric_total"}
LINE = re.compile(r"^(\w+)\{(.*)\} (\S+)$", re.M)
# Trần của một lượt /chat trong agent-api là 8 lần gọi mô hình, mỗi lần 4000 token ra. Cộng một lần của research-agent.
CALLS, INPUT, OUTPUT = 9, 12_000, 4_000


class Unmeasured(RuntimeError):
    """Không đo được chi phí nên không được gọi tiếp."""


class OverBudget(RuntimeError):
    """Lượt gọi tiếp theo có thể vượt ngân sách."""


def parse(page):
    """{calls, input, output, usd} của hai key, chỉ tính alias llm. None nếu trang không phải metrics của LiteLLM."""
    if f"# TYPE {SERIES['usd']}" not in page and f"# HELP {SERIES['usd']}" not in page:
        return None
    total = dict.fromkeys(SERIES, 0.0)
    names = {series: name for name, series in SERIES.items()}
    for series, labels, value in LINE.findall(page):
        if series in names and 'requested_model="llm"' in labels and any(f'api_key_alias="{key}"' in labels for key in KEYS):
            total[names[series]] += float(value)
    return total if all(math.isfinite(v) and v >= 0 for v in total.values()) else None


def counters():
    status, _, page = http("GET", f"{LITELLM}/metrics/")
    return parse(page) if status == 200 else None


def prices():
    """(USD mỗi token vào, USD mỗi token ra) theo bảng giá của LiteLLM, None nếu nó không biết giá mô hình này."""
    status, _, text = http("GET", f"{LITELLM}/model/info", headers={"Authorization": f"Bearer {SECRETS['LITELLM_MASTER_KEY']}"})
    if status != 200:
        return None
    info = next((m["model_info"] for m in json.loads(text)["data"] if m["model_name"] == "llm"), {})
    pair = info.get("input_cost_per_token"), info.get("output_cost_per_token")
    return pair if all(isinstance(p, (int, float)) and p > 0 for p in pair) else None


class Meter:
    """budget là trần của lượt chạy, None nghĩa là chỉ đo. Khi có trần thì phải đo được và phải biết giá."""

    def __init__(self, budget=None, read=counters, price=prices):
        if budget is not None and (not math.isfinite(budget) or budget <= 0):
            raise Unmeasured("RUN_BUDGET_USD phải là số dương hữu hạn")
        self.budget, self.read, self.price = budget, read, price()
        self.start = self.last = read()
        self.reserve = CALLS * (INPUT * self.price[0] + OUTPUT * self.price[1]) if self.price else None
        if budget is not None and (self.start is None or self.price is None):
            raise Unmeasured("đã đặt RUN_BUDGET_USD nhưng không đọc được bộ đếm hoặc LiteLLM không biết giá của mô hình")

    def used(self):
        """Phần tăng thêm từ đầu lượt. None nếu thiếu số liệu hoặc LiteLLM đã khởi động lại giữa chừng."""
        if self.start is None or self.last is None or any(self.last[k] < self.start[k] for k in SERIES):
            return None
        return {k: self.last[k] - self.start[k] for k in SERIES}

    def before(self):
        """Gọi trước mỗi lượt có tính phí."""
        if self.budget is None:
            return
        if self.last is None:
            raise Unmeasured("chưa xác nhận được chi phí lần trước")
        current = self.read()
        if current is None or any(current[k] < self.last[k] for k in SERIES):
            self.last = None
            raise Unmeasured("mất số đo hoặc bộ đếm bị đặt lại")
        self.last = current
        if (used := self.used()) is None:
            raise Unmeasured("mất số đo chi phí, dừng các lượt có tính phí")
        if used["usd"] + self.reserve > self.budget:
            raise OverBudget(f"đã dùng {used['usd']:.6f} USD, lượt tiếp theo có thể tới {self.reserve:.6f} USD, vượt trần {self.budget} USD")

    def after(self):
        """Chờ lượt vừa xong được đếm: mỗi lượt có ít nhất một lời gọi mô hình mới."""
        previous = self.last

        def counted():
            now = self.read()
            if not now or (previous and now["calls"] <= previous["calls"]):
                return None
            if self.budget is not None and now["usd"] <= previous["usd"]:
                return None
            return now
        self.last = wait_for(counted, 15, 1)[0]
        if self.budget is not None:
            if (not self.last or any(self.last[k] < previous[k] for k in SERIES)
                    or self.last["usd"] <= previous["usd"]):
                self.last = None
                raise Unmeasured("chưa xác nhận được số lời gọi và chi phí, dừng lượt thử")
            if self.used()["usd"] > self.budget:
                raise OverBudget("chi phí thực vượt ngân sách, dừng lượt thử")


def ledger(since):
    """[(key, mô hình, số lời gọi, token vào, token ra, USD)] theo sổ của LiteLLM từ mốc thời gian (giây, UTC). None nếu không đọc được."""
    sql = (f"""SELECT k.key_alias || '|' || s.model || '|' || count(*) || '|' || sum(s.prompt_tokens) || '|' || sum(s.completion_tokens) || '|' || sum(s.spend)
               FROM "LiteLLM_SpendLogs" s JOIN "LiteLLM_VerificationToken" k ON k.token = s.api_key
               WHERE s.model_group = 'llm' AND k.key_alias IN ('agent-api', 'research-agent') AND s."startTime" >= to_timestamp({since:.3f}) AT TIME ZONE 'UTC'
               GROUP BY k.key_alias, s.model ORDER BY 1""")
    result = role_sql("litellm", "litellm", sql)
    if result.returncode:
        return None
    return [(a, m, int(n), int(i), int(o), float(usd)) for a, m, n, i, o, usd in (line.split("|") for line in result.stdout.splitlines())]


def reconcile(since, calls, seconds=100):
    """Chờ sổ có đủ số lời gọi đã đếm được. Trả (các dòng, đã đủ hay chưa)."""
    rows, _ = wait_for(lambda: (lambda found: found if found and sum(r[2] for r in found) >= calls else None)(ledger(since)), seconds, 5)
    return (rows, True) if rows else (ledger(since), False)
