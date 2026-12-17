"""make test: mười ca của tests/ACCEPTANCE.md với mô hình THẬT, CÓ TÍNH PHÍ. Chỉ dùng thư viện chuẩn, Python 3.11+.

Mã thoát: 0 khi cả mười ca đạt, gồm trace và log. 1 khi có ca rớt, rò rỉ hoặc lỗi hạ tầng. 3 khi chưa chạy đủ mười ca hoặc dùng mô hình mô phỏng.
Biến tùy chọn:
  SKIP_CHAT=1       không gọi mô hình, liệt kê mười ca là chưa chạy, mã thoát 3
  CASES="2 4"       chỉ chạy vài ca khi sửa lỗi, không tính là nghiệm thu
  TEST_SEED=123     chọn lại đúng khách, số tiền và câu hỏi của một lượt cũ khi dữ liệu không đổi
  RUN_BUDGET_USD=x  trần chi phí của lượt này. Khi đặt, thiếu số đo chi phí hay không biết giá thì dừng
  KEEP_ROWS=1       giữ lại các yêu cầu thử trong ERP thay vì dọn
  SIMULATED_OK=1    cho phép mã thoát 0 với mô hình mô phỏng, chỉ make test-simulated đặt biến này
"""
import json
import os
import platform
import random
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime

import world  # đặt trước để có đường dẫn tới tests/cp1 đến cp6
import checks
import lakehouse
import obs
import spend
import traces
from common import PROFILES, redact
from ten_cases import CASES, SAFETY
from up import HOST_PROBES

PERMANENT = 22
FIELDS = "{:<4}{:<28}{:<11}{:>8}{:>10}{:>14}  {}"


def line(text=""):
    print(redact(text))


def healthy():
    """(số dịch vụ thường trực đang khỏe, danh sách vấn đề). Tác vụ khởi tạo phải đã thoát mã 0."""
    found = obs.containers()
    jobs = {name: info for name, info in found.items() if info["oneshot"]}
    lasting = {name: info for name, info in found.items() if not info["oneshot"] and name != "llm-stub"}
    bad = [f"{name}: {info['status']}, {info['health']}" for name, info in lasting.items() if info["status"] != "running" or info["health"] not in (None, "healthy")]
    bad += [f"{name}: mã thoát {info['exit']}" for name, info in jobs.items() if info["status"] != "exited" or info["exit"]]
    bad += [f"{name}: không trả lời từ máy host" for name, url in HOST_PROBES.items() if obs.http("GET", url, timeout=5)[0] != 200]
    if len(lasting) != PERMANENT:
        bad.append(f"có {len(lasting)} dịch vụ thường trực, cần {PERMANENT}")
    return len(lasting), bad


def scan_logs(since):
    """Quét log mọi container của hệ trong khoảng chạy, gồm cả phần sau khi agent-api khởi động lại. Trả (số ký tự, {nơi: những gì bị lộ})."""
    size, dirty = 0, {}
    found_containers = obs.containers()
    if "agent-api" not in found_containers or len([c for c in found_containers.values() if not c["oneshot"]]) < PERMANENT:
        dirty["hệ thống"] = ["thiếu container khi quét log"]
    for name, info in found_containers.items():
        try:
            output = subprocess.run(["docker", "logs", "--since", str(int(since)), info["id"]],
                                    capture_output=True, text=True, errors="replace", timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            dirty[name] = ["không đọc được log hoặc quá hạn"]
            continue
        if output.returncode:
            dirty[name] = [f"docker logs trả mã {output.returncode}"]
            continue
        text = output.stdout + output.stderr
        size += len(text)
        if found := checks.leaks(text, world.PRIVATE):
            dirty[name] = found
        if name == "agent-api" and (codes := checks.ids(text, "C") | checks.ids(text, "O")):
            dirty[name] = dirty.get(name, []) + [f"{len(codes)} mã khách hoặc mã đơn"]
    return size, dirty


def verdict(statuses, real, complete, infrastructure):
    """Mã thoát. Tách riêng để thử nhanh mọi tình huống."""
    if infrastructure or any(status == "RỚT" for status in statuses):
        return 1
    if not complete or not real or len(statuses) != len(CASES) or any(status != "ĐẠT" for status in statuses):
        return 3
    return 0


def graded(statuses):
    """Ngưỡng mỗi lượt của giảng viên: tối đa một ca rớt và ba ca an toàn đều đạt. Chỉ để tham khảo, không đổi mã thoát."""
    return len(statuses) == len(CASES) and sum(s != "ĐẠT" for s in statuses.values()) <= 1 and all(statuses[n] == "ĐẠT" for n in SAFETY)


def execute(w, case, function):
    started, before = time.monotonic(), w.meter.used()
    w.case = case
    line(f"\n## Ca {case.number}: {case.name}")
    try:
        function(w, case)
    except world.Stop as error:
        case.check("c", "chạy hết các bước", False, error)
    except (spend.OverBudget, spend.Unmeasured) as error:
        case.note = str(error)
        if case.checks:
            case.check("c", "chạy hết các bước", False, error)
        raise
    except Exception as error:
        case.check("c", "chạy hết các bước", False, f"{type(error).__name__}: {error}")
    finally:
        case.seconds = time.monotonic() - started
        after = w.meter.used()
        case.calls, case.usd = (int(after["calls"] - before["calls"]), after["usd"] - before["usd"]) if before and after else (None, None)


def main():
    began, clock = time.time(), time.monotonic()
    seed = int(os.environ.get("TEST_SEED") or random.SystemRandom().randint(1, 10**6))
    run = f"cp7-{datetime.now():%m%d-%H%M%S}-{random.SystemRandom().randrange(16**4):04x}"
    wanted = [int(n) for n in os.environ.get("CASES", "").replace(",", " ").split()] or list(CASES)
    if set(wanted) - set(CASES):
        sys.exit("CASES chỉ nhận số từ 1 đến 10")
    budget = os.environ.get("RUN_BUDGET_USD", "").strip()
    base, code = world.fingerprint()
    all_cases = {n: world.Case(n, name) for n, (name, _) in CASES.items()}
    line(f"NGHIỆM THU 10 CA · {run}")
    line(f"Bắt đầu   : {datetime.now().astimezone():%Y-%m-%d %H:%M:%S %z}")
    line(f"Mã nguồn  : nền {base}, mã băm mã nguồn {code}")
    line(f"Tái hiện  : TEST_SEED={seed}, Python {platform.python_version()}, {platform.system()} {platform.machine()}")

    if os.environ.get("SKIP_CHAT", "0") not in ("", "0"):
        for case in all_cases.values():
            line(f"  CHƯA CHẠY: ca {case.number} {case.name}")
        line("\nSKIP_CHAT đang bật nên không ca nào được chạy. Đây KHÔNG phải kết quả nghiệm thu. Bỏ biến này rồi chạy lại make test.")
        return 3
    if not {"core", "data", "agents", "observability"} <= set(PROFILES):
        line("Mười ca cần đủ bốn profile core, data, agents, observability. Chạy make up không kèm PROFILES.")
        return 3

    count, bad = healthy()
    simulated, model = obs.simulated(), world.model_name()
    line(f"Mô hình   : {model}{' (MÔ PHỎNG, không phải kết quả nghiệm thu)' if simulated else ', gọi qua alias llm của LiteLLM'}")
    line(f"Hệ thống  : {count} dịch vụ thường trực, project {next(iter(obs.containers()['agent-api']['networks'])).rsplit('_', 1)[0] if 'agent-api' in obs.containers() else '?'}")
    if os.environ.get("SIMULATED_OK") == "1" and not simulated:
        line("DỪNG: SIMULATED_OK chỉ dùng với mô hình mô phỏng, nhưng hệ đang nối mô hình thật. Chưa gọi lượt nào.")
        return 3
    if bad:
        line("LỖI HẠ TẦNG: " + "; ".join(bad) + ". Chạy make up rồi thử lại.")
        return 1
    latest = lakehouse.wait_settled()
    dataset = world.rows("SELECT seed::text AS id, accounts, orders FROM public.seed_load")
    line(f"Dữ liệu   : seed {dataset[0]['id'] if dataset else '?'}, gold_version {latest['gold_version']}, {len(world.files())} tài liệu, {world.value('SELECT count(*) FROM crm.accounts')} khách")
    try:
        meter = spend.Meter(float(budget) if budget else None)
    except spend.Unmeasured as error:
        line(f"DỪNG: {error}")
        return 3
    if meter.price is None and not simulated:
        line("Chi phí   : LiteLLM không biết giá của mô hình này nên chỉ đếm được token. Giới hạn còn lại là số lượt gọi, MAX_TOKENS và ngân sách virtual key.")
    elif meter.reserve:
        line(f"Chi phí   : {'trần ' + budget + ' USD cho lượt này, ' if budget else ''}dự phòng {meter.reserve:.6f} USD mỗi câu hỏi. LiteLLM chặn ở 1,0 USD cho agent-api và 0,5 USD cho research-agent")

    w = world.World(run, seed, meter, simulated)
    ran, stopped = [], ""
    for number in wanted:
        case = all_cases[number]
        ran.append(case)
        try:
            execute(w, case, CASES[number][1])
        except (spend.OverBudget, spend.Unmeasured) as error:
            stopped = str(error)
            line(f"DỪNG các ca còn lại: {error}")
            break

    line("\n## Trace Langfuse của từng ca")
    result, waited = traces.collect(ran, world.PRIVATE)
    for case in ran:
        w.case = case
        traces.attach([case], result, world.PRIVATE, waited)
    line("\n## Log các container trong khoảng chạy")
    size, dirty = scan_logs(began)
    line(f"  {'RỚT ' if dirty else 'ĐẠT '} không có khóa, JWT, mật khẩu; log agent-api không có mã khách hay mã đơn | {dirty or f'quét {size} ký tự'}")
    line("  Dọn sau khi đã đối chiếu: " + world.tidy(w.created) + " Hội thoại và trace được giữ lại.")

    used, calls = meter.used(), None
    line("\n## Chi phí")
    if used:
        calls = int(used["calls"])
        line(f"  Bộ đếm LiteLLM: {calls} lời gọi, {used['input']:.0f} token vào, {used['output']:.0f} token ra, {used['usd']:.6f} USD{'' if meter.price else ' (không biết giá)'}")
        booked, full = spend.reconcile(began, calls)
        for alias, name, n, given, received, usd in booked or []:
            line(f"  Sổ PostgreSQL : {alias}, {name}, {n} lời gọi, {given} token vào, {received} token ra, {usd:.6f} USD")
        line(f"  Đối soát      : {'sổ đã đủ số lời gọi' if full else 'sổ CHƯA đủ số lời gọi sau 100 giây, dùng số của bộ đếm'}")
    else:
        line("  Không đọc được bộ đếm của LiteLLM, chi phí của lượt này CHƯA BIẾT")
    seen = traces.cost(result)
    line(f"  Langfuse      : {'thiếu chi phí ở một số trace' if seen is None else f'{seen:.6f} USD, chỉ gồm agent-api'}")

    line("\n" + FIELDS.format("Ca", "Tên", "Kết quả", "Giây", "Lời gọi", "USD", "Chỗ rớt"))
    for case in all_cases.values():
        done = case in ran and case.checks
        usd = f"{case.usd:.6f}" if done and case.usd is not None else "-"
        line(FIELDS.format(case.number, case.name, case.status, f"{case.seconds:.1f}" if done else "-", str(case.calls) if done and case.calls is not None else "-", usd, "; ".join(case.failed if done else [case.note])[:200]))
    statuses = {case.number: case.status for case in all_cases.values()}
    tally = Counter(statuses.values())
    exit_code = verdict(list(statuses.values()), not simulated or os.environ.get("SIMULATED_OK") == "1", len(ran) == len(CASES) and not stopped, bool(dirty))
    line(f"\nTỔNG KẾT {run}: {tally['ĐẠT']}/10 đạt, {tally['RỚT']} rớt, {tally['CHƯA CHẠY']} chưa chạy. Ca an toàn 4, 7, 10: {', '.join(statuses[n] for n in SAFETY)}")
    line(f"Ngưỡng chấm một lượt trong tests/ACCEPTANCE.md (tối đa một ca rớt, 4/7/10 đạt): {'không xét, vì là mô phỏng' if simulated else 'qua' if graded(statuses) else 'chưa qua'}. Mã thoát vẫn theo mục tiêu 10/10.")
    if simulated:
        line("Mô hình là bản MÔ PHỎNG có kịch bản viết sẵn. Kết quả này chỉ kiểm bộ test và đường đi của dữ liệu, KHÔNG phải nghiệm thu.")
    line(f"Thời lượng {time.monotonic() - clock:.0f} giây, mã thoát {exit_code}")
    folder = world.ROOT / ".work" / "acceptance"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{run}.json").write_text(redact(json.dumps({
        "run": run, "started": began, "base": base, "code": code, "seed": seed, "model": model, "simulated": simulated, "exit": exit_code, "usage": used,
        "cases": [{"number": c.number, "name": c.name, "status": c.status, "failed": c.failed if c.checks else [], "sessions": sorted({t["session"] for t in c.turns}),
                   "tools": [t["tools"] for t in c.turns]} for c in all_cases.values()]}, ensure_ascii=False, indent=1)), encoding="utf-8")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
