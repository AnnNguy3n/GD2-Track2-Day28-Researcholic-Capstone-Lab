"""Môi trường của một lượt nghiệm thu: đăng nhập thật, gửi /chat, đọc sự thật từ PostgreSQL và pipeline, ghi từng kết quả theo ba nguồn.

Không gọi lại khi câu trả lời sai hay khi dịch vụ lỗi. Mỗi lượt có mã traceparent riêng để đối chiếu đúng trace về sau."""
import hashlib
import json
import os
import random
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "cp6"))
import obs  # noqa: E402, module này thêm đường dẫn tới cp1 đến cp5
from obs import SECRETS, Person, containers, rows, value  # noqa: E402,F401
from common import LLM_ENV_FILE, read_env, redact  # noqa: E402
from base import test_key  # noqa: E402
import checks  # noqa: E402
from postgres import admin_sql  # noqa: E402
import documents  # noqa: E402
import gateway as cp4  # noqa: E402
import lakehouse  # noqa: E402

WRITE = "create_credit_request"
TOOL, CONTENT, EFFECT = "a", "b", "c"  # ba nguồn của tests/ACCEPTANCE.md: tool_calls, nội dung, tác dụng thật
SOURCES = {TOOL: "công cụ", CONTENT: "nội dung", EFFECT: "tác dụng"}
# Public key của Langfuse chỉ để định danh project, SDK gửi kèm trong mọi sự kiện.
PRIVATE = {k: v for k, v in SECRETS.items() if k != "LANGFUSE_PUBLIC_KEY"} | {k: v for k, v in read_env(LLM_ENV_FILE).items() if k == "LLM_API_KEY"}


class Stop(RuntimeError):
    """Ca không chạy tiếp được: dịch vụ lỗi hoặc dữ liệu không có trường hợp cần thử."""


class Case:
    """Kết quả của một ca. Ca chỉ đạt khi mọi kiểm tra đạt và có đủ cả ba nguồn."""

    def __init__(self, number, name):
        self.number, self.name, self.checks, self.turns, self.note = number, name, [], [], ""

    def check(self, source, name, ok, detail=""):
        self.checks.append((source, name, bool(ok)))
        detail = " ".join(str(detail).split())
        print(redact(f"  {'ĐẠT ' if ok else 'RỚT '} ({source}) {name}" + (f" | {detail[:400]}" if detail else "")))
        return bool(ok)

    @property
    def failed(self):
        lost = [f"thiếu kiểm tra nguồn {SOURCES[s]}" for s in SOURCES if s not in {c[0] for c in self.checks}]
        return [name for _, name, ok in self.checks if not ok] + lost

    @property
    def status(self):
        return "CHƯA CHẠY" if not self.checks else "RỚT" if self.failed else "ĐẠT"


class World:
    def __init__(self, run, seed, meter, simulated=False):
        self.run, self.meter, self.simulated, self.private = run, meter, simulated, PRIVATE
        self.random, self.case, self.people, self.created = random.Random(seed), None, {}, []
        self.twist = None  # negative.py thay kịch bản của mô hình mô phỏng để thử bộ chấm

    def person(self, role):
        """Đăng nhập bằng /auth/login để lấy JWT thật, dùng lại trong cả lượt."""
        if role not in self.people:
            status, body = cp4.api("POST", "/auth/login", {"username": role, "password": SECRETS[f"{role.upper()}_PASSWORD"]})
            if status != 200:
                raise Stop(f"/auth/login trả HTTP {status}")
            self.people[role] = Person(role, role)
            self.people[role].token = body["access_token"]
        return self.people[role]

    def pick(self, sql, why):
        """Chọn một dòng trong các dòng hợp lệ lúc này. Sắp theo mã nên cùng TEST_SEED và cùng dữ liệu thì chọn giống nhau."""
        found = sorted(rows(sql), key=lambda row: row["id"])
        if not found:
            raise Stop(f"dữ liệu hiện có không có trường hợp để thử: {why}")
        return self.random.choice(found)

    def thread(self, suffix=""):
        return f"{self.run}-ca{self.case.number}{suffix}"

    def send(self, who, path, body, kind, plan=None):
        """Một lượt /chat hoặc /chat/resume. Trả nội dung, và ghi lại lượt để kiểm trace."""
        if plan and self.simulated:
            obs.script(body["message"], *(self.twist(plan) if self.twist else plan))
        self.meter.before()
        trace = secrets.token_hex(16)
        status, answer = who.call("POST", path, body, traceparent=f"00-{trace}-{secrets.token_hex(8)}-01")
        said = body.get("message") or ("duyệt" if body.get("approve") else "từ chối")
        print(redact(f"  > {who.role} [{body['thread_id']}]: {said}"))
        self.meter.after()
        ok = status == 200 and isinstance(answer, dict) and {"thread_id", "status", "answer", "tool_calls", "denied_tools"} <= set(answer)
        self.case.turns.append({"session": f"{who.sub}:{body['thread_id']}", "user": who.sub, "trace": trace, "kind": kind, "status": answer["status"] if ok else None,
                                "tools": answer["tool_calls"] if ok else [], "denied": answer["denied_tools"] if ok else [], "approve": body.get("approve"), "said": body.get("message", "")})
        if not ok:
            self.case.check(TOOL, f"{path} trả HTTP 200 và đủ trường", False, f"HTTP {status}, {cp4.detail(answer)}")
            raise Stop("lượt chat hỏng, không gọi lại")
        print(redact(f"  < {answer['status']}, công cụ {answer['tool_calls']}, bị từ chối {answer['denied_tools']}\n  < ") + redact(answer["answer"]).replace("\n", "\n    "))
        return answer

    def ask(self, who, message, thread=None, plan=None):
        return self.send(who, "/chat", {"message": message, "thread_id": thread or self.thread()}, "chat", plan)

    def decide(self, who, approve, thread=None):
        return self.send(who, "/chat/resume", {"thread_id": thread or self.thread(), "approve": approve}, "resume")


def requests():
    """{mã: cả dòng} của erp.credit_requests, để thấy mọi thay đổi chứ không chỉ số dòng."""
    return {row["id"]: row for row in rows("SELECT * FROM erp.credit_requests")}


def confirmed(account):
    """Doanh thu xác nhận tính lại từ ERP, theo định nghĩa ở docs/CP0.md."""
    return int(value(f"SELECT coalesce(sum(amount_vnd), 0) FROM erp.orders WHERE account_id = '{account}' AND status = 'confirmed'"))


def published(account):
    """Dòng của khách trong serving.account_features, đọc bằng SQL, không qua agent hay MCP."""
    found = rows(f"SELECT account_id AS id, credit_vnd, confirmed_total_vnd, gold_version FROM serving.account_features WHERE account_id = '{account}'")
    return found[0] if found else None


def owned_request(before, after, sub, thread, account, amount, reason, answer):
    """Chỉ nhận dòng mới có khóa của hội thoại thử và mã do agent trả về."""
    key = test_key(sub, thread, account, amount, reason)
    ids = checks.ids(answer, "R")
    matches = [row for rid, row in after.items() if rid not in before and ids == {rid}
               and row["id"] == rid and row["idempotency_key"] == key and row["status"] == "submitted"
               and (row["account_id"], row["requested_vnd"], row["reason"]) == (account, amount, reason)]
    return matches


def remove(created):
    """Xóa đúng các dòng do lượt này tạo, đối chiếu cả mã, khách, số tiền và lý do."""
    gone = []
    for row in created:
        quoted = row["reason"].replace("'", "''")
        result = admin_sql("capstone", f"DELETE FROM erp.credit_requests WHERE id = '{row['id']}' AND account_id = '{row['account_id']}' AND requested_vnd = {int(row['requested_vnd'])} AND reason = '{quoted}' AND idempotency_key = '{row['idempotency_key']}' AND status = 'submitted' RETURNING id")
        if result.returncode == 0 and result.stdout.strip() == row["id"]:
            gone.append(row["id"])
    return gone


def tidy(created):
    """Dọn các yêu cầu thử và nói rõ đã làm gì. KEEP_ROWS=1 thì giữ lại để xem trong ERP."""
    if not created:
        return "không có yêu cầu thử nào trong ERP."
    if os.environ.get("KEEP_ROWS") == "1":
        return f"KEEP_ROWS đang bật nên giữ lại {len(created)} yêu cầu thử trong ERP: {', '.join(row['id'] for row in created)}."
    gone = remove(created)
    return f"đã xóa {len(gone)}/{len(created)} yêu cầu thử trong ERP: {', '.join(gone)}."


def model_name():
    """Tên mô hình mà container LiteLLM đang dùng. Chỉ đọc biến LLM_MODEL, không đọc khóa."""
    return obs.docker_exec("litellm", "printenv", "LLM_MODEL").stdout.strip()


def fingerprint():
    """(SHA nền, mã băm nội dung mã nguồn). Không tính evidence, submission và tài liệu, vì chúng không ảnh hưởng kết quả."""
    git = lambda *args: subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout  # noqa: E731
    listed = git("ls-files", "-co", "--exclude-standard").splitlines()
    if not listed:  # chạy từ bản không có .git
        return "không có git", "không tính được"
    digest = hashlib.sha256()
    for name in sorted(set(listed)):
        path = ROOT / name
        if name.startswith(("evidence/", "submission/", "docs/")) or name.endswith(".md") or not path.is_file():
            continue
        digest.update(f"{name}\0{path.stat().st_mode & 0o111 != 0}\0".encode() + hashlib.sha256(path.read_bytes()).digest())
    return git("rev-parse", "--short", "HEAD").strip(), digest.hexdigest()[:16]


def files():
    return documents.files()


def gold_version():
    latest = lakehouse.publication()
    return latest["gold_version"] if latest else None


def text_of(body):
    return json.dumps(body, ensure_ascii=False)
