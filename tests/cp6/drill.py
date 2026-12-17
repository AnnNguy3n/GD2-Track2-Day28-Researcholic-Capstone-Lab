"""Diễn tập trên project test riêng. Có dừng dịch vụ nên từ chối chạy trên hệ chính vin-day28."""
import contextlib
import json
import os
import subprocess
import time

from obs import ALERTS, Person, containers, forget, local, prometheus, query, scalar, script, simulated, traces, unique, use, wait_for

WINDOW = 15 * 60
OK = 'day28_pipeline_steps_total{step="bronze",outcome="ok"}'


def private_project(t):
    name = os.environ.get("COMPOSE_PROJECT_NAME", "")
    return t.check("đang ở project test riêng", name and name != "vin-day28", name or "chưa đặt COMPOSE_PROJECT_NAME, không dừng gì cả")


@contextlib.contextmanager
def stopped(service):
    """Dừng một container và luôn bật lại, kể cả khi bài kiểm hỏng hoặc bị Ctrl+C."""
    container = containers()[service]["id"]
    subprocess.run(["docker", "stop", container], capture_output=True, check=True)
    try:
        yield
    finally:
        subprocess.run(["docker", "start", container], capture_output=True, check=True)
        print(f"  {local()}  đã bật lại {service}")


def healthy(service, seconds=180):
    return wait_for(lambda: containers()[service]["health"] == "healthy", seconds, 3)


def alerts():
    """{tên cảnh báo, kèm target nếu có: (trạng thái, activeAt)}"""
    return {a["labels"]["alertname"] + (f" {a['labels']['job']}" if "job" in a["labels"] else ""): (a["state"], a["activeAt"][:19] + "Z") for a in prometheus("alerts")["alerts"]}


def last_ok():
    """Thời điểm của mẫu đầu tiên có lần bronze ok cuối cùng, đọc từ các mẫu thô trong Prometheus."""
    found = prometheus("query", query=f"{OK}[5m]")["result"]
    samples = [(float(at), float(v)) for at, v in found[0]["values"]] if found else []
    return next((b[0] for a, b in reversed(list(zip(samples, samples[1:]))) if b[1] > a[1]), None)


def without_langfuse(t):
    """Dừng Langfuse web thật rồi chat. Trace của lượt đó được phép mất, lượt chat thì không."""
    if not private_project(t):
        return
    if not simulated():
        return t.skip("chat khi Langfuse tắt", "cần mô hình mô phỏng để không tốn phí")
    run = unique("cp6-drill")
    person = Person("analyst", run)
    message = script(f"Langfuse đang tắt {run}", use(("describe_dataset", {"name": "crm.accounts"})), {"text": "xong"})
    try:
        with stopped("langfuse-web"):
            started = time.monotonic()
            codes = [person.chat(message, f"tat-{i}")[0] for i in range(3)]
            took = time.monotonic() - started
            t.check("ba lượt chat vẫn trả 200 khi Langfuse tắt", codes == [200] * 3 and took < 30, f"{codes}, tổng {took:.1f} giây")
        t.check("Langfuse khỏe lại", healthy("langfuse-web")[0])
        status, _ = person.chat(message, "bat")
        found, waited = wait_for(lambda: [x for x in traces(f"{run}:bat") if x["name"] == "agent-chat"], 90, 3)
        t.check("lượt sau đó có trace trở lại, không phải khởi động lại agent-api", status == 200 and found, f"sau {waited:.0f} giây")
        kept = sum(len([x for x in traces(f"{run}:tat-{i}") if x["name"] == "agent-chat"]) for i in range(3))
        print(f"  (trace của ba lượt lúc Langfuse tắt: còn {kept}/3, SDK chỉ gửi lại trong vài giây)")
    finally:
        forget(run)


def pipeline(t):
    if not private_project(t):
        return
    state = alerts()
    ready = t.check("trước khi dừng: 10/10 target up", scalar("count(up == 1)") == 10)
    ready &= bool(t.check("trước khi dừng: bronze ok đều mỗi phút", (scalar(f"sum(increase({OK}[5m]))") or 0) >= 3, f"{scalar(f'sum(increase({OK}[5m]))') or 0:.1f} lần trong 5 phút"))
    ready &= bool(t.check("trước khi dừng: không có cảnh báo nào", not state, state))
    if not ready:
        return print("  Trạng thái ban đầu chưa đạt nên không dừng pipeline.")
    seen, marks = {}, {}

    def watch(label, done, seconds):
        """Đọc API mỗi 5 giây, in mỗi lần trạng thái đổi, dừng khi done() đúng."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            now = {"up{pipeline}": str(int(scalar('up{job="pipeline"}') or 0))} | {name: f"{s}, activeAt {at}" for name, (s, at) in alerts().items()}
            for name in sorted(set(seen) | set(now)):
                if seen.get(name) != now.get(name):
                    print(f"  {local()}  {name}: {now.get(name, 'hết')}")
                    marks.setdefault((name, (now.get(name) or "hết").split(",")[0]), time.time())
            seen.clear()
            seen.update(now)
            if done(now):
                return True
            time.sleep(5)
        print(f"  {local()}  hết {seconds} giây mà chưa thấy: {label}")
        return False

    firing = lambda name: lambda now: now.get(name, "").startswith("firing")  # noqa: E731
    watch("up", lambda now: True, 10)
    with stopped("pipeline"):
        down, ok_at = time.time(), last_ok()
        print(f"  {local(down)}  đã dừng pipeline, lần bronze ok cuối Prometheus thấy lúc {local(ok_at)}")
        t.check("ScrapeDown bật khi mất target 1 phút", watch("ScrapeDown firing", firing("ScrapeDown pipeline"), 150), f"{marks.get(('ScrapeDown pipeline', 'firing'), down) - down:.0f} giây sau khi dừng")
        t.check("ScrapeDown có qua pending trước", ("ScrapeDown pipeline", "pending") in marks)
        left = ok_at + WINDOW + 90 - time.time()
        fired = watch("PipelineStalled firing", firing("PipelineStalled"), left)
        waited = marks.get(("PipelineStalled", "firing"), 0) - ok_at
        t.check("PipelineStalled bật đúng lúc đủ 15 phút từ lần ok cuối, không sớm hơn, không chờ thêm", fired and WINDOW - 5 <= waited <= WINDOW + 45, f"{waited / 60:.2f} phút" if fired else "chưa bật")
        t.check("chỉ hai cảnh báo liên quan bật", {name.split()[0] for name, _ in marks if name.split()[0] in ALERTS} == {"ScrapeDown", "PipelineStalled"})
        t.check("9 target còn lại vẫn up", scalar("count(up == 1)") == 9)
    back = time.time()
    t.check("pipeline healthy lại", healthy("pipeline")[0], f"{time.time() - back:.0f} giây")
    cleared = watch("hết cảnh báo", lambda now: now["up{pipeline}"] == "1" and len(now) == 1, 420)
    t.check("DAG theo lịch tự chạy lại, hai cảnh báo tự hết", cleared, f"{time.time() - back:.0f} giây sau khi bật lại")
    t.check("bronze có lần ok mới", (scalar(f"sum(increase({OK}[3m]))") or 0) > 0)
    t.check("10/10 target up", scalar("count(up == 1)") == 10)
    t.check("mọi luật vẫn tính được", all(rule["health"] == "ok" for group in prometheus("rules")["groups"] for rule in group["rules"]), json.dumps(sorted(f"{m['job']}" for m, _ in query("up == 1"))))
