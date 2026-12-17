"""Sandbox thật: giới hạn, lỗi, dọn dẹp. Không cần mô hình."""
import json
import subprocess
import threading
import time

from base import SECRETS, containers, cp4, leftovers, primes_below, runner
from harness import wait_for
from platform_core import verify_services

MIB = 2**20
TOKEN = SECRETS["SANDBOX_TOKEN"]
OK, ERROR, TIMEOUT = (f'day28_sandbox_runs_total{{outcome="{name}"}}' for name in ("ok", "error", "timeout"))


def run(code):
    return runner("POST", "/run", {"code": code}, TOKEN)[1]


def scrape():
    status, text = runner("GET", "/metrics", token=SECRETS["METRICS_TOKEN"])
    return cp4.samples(text) if status == 200 else {}


def verify(t):
    found = containers()
    info, project = found["sandbox-runner"], next(iter(found["agent-api"]["networks"])).rsplit("_", 1)[0]
    verify_services(t, found, {"sandbox-runner": (f"{project}-sandbox-runner", 384 * MIB, {}, {"sandbox-net"})}, {})
    holders = sorted(name for name, item in found.items() if any(m["Destination"] == "/var/run/docker.sock" for m in item["mounts"]))
    t.check("chỉ sandbox-runner nhận Docker socket", holders == ["sandbox-runner"], ", ".join(holders))
    image = found["sandbox-image"]
    t.check("image của sandbox ghim theo digest và đã có sẵn", image["exit"] == 0 and "@sha256:" in image["image"], image["image"])
    internal = subprocess.run(["docker", "network", "inspect", "-f", "{{.Internal}}", next(iter(info["networks"]))], capture_output=True, text=True).stdout.strip()
    t.check("sandbox-net là mạng nội bộ", internal == "true", internal)
    for label, token in (("không có token", None), ("sai token", "sai"), ("JWT của admin", cp4.token("admin"))):
        codes = [runner("POST", "/run", {"code": "1"}, token)[0], runner("GET", "/probe", token=token)[0]]
        t.check(f"runner từ chối {label}", codes == [401, 401], codes)
    t.check("dịch vụ ngoài sandbox-net không tới được runner", runner("GET", "/health", service="research-agent")[0] == 0)
    status, body = cp4.api("GET", "/sandbox/probe", value=cp4.token("viewer"))
    kernel = subprocess.run(["docker", "info", "-f", "{{.KernelVersion}}"], capture_output=True, text=True).stdout.strip()
    runtimes = json.loads(subprocess.run(["docker", "info", "-f", "{{json .Runtimes}}"], capture_output=True, text=True).stdout)
    t.check("/sandbox/probe trả kernel và runtime đo thật", status == 200 and body["runtime"] == ("runsc" if "runsc" in runtimes else "runc") and (body["runtime"] == "runsc" or body["kernel"] == kernel), body)
    t.check("/sandbox/probe cần JWT", cp4.api("GET", "/sandbox/probe")[0] == 401)
    status, body = cp4.tool("viewer", "run_python", code="print(sum(range(1, 101)))")
    t.check("run_python qua /tools/call tính đúng", status == 200 and body["result"]["stdout"].strip() == "5050", body)
    t.check("không còn container tạm nào", not leftovers(), leftovers())


def behaviour(t):
    before = scrape()
    n, m = 4321, 2000
    result = run(f"print(sum(range(1, {n + 1})), sum(all(k % d for d in range(2, int(k**.5) + 1)) for k in range(2, {m})))")
    t.check(f"tổng 1..{n} và số nguyên tố dưới {m} khớp kết quả tính ngoài sandbox", result["stdout"].split() == [str(n * (n + 1) // 2), str(primes_below(m))] and result["exit_code"] == 0, result)
    who = json.loads(run("import os, json; s = open('/proc/self/status').read(); print(json.dumps([os.getuid(), os.getgid(), "
                         "[l.split()[1] for l in s.splitlines() if l.startswith(('CapEff', 'NoNewPrivs', 'Seccomp:'))], "
                         # Kernel của Docker Desktop tạo sẵn vài card tunnel ở trạng thái tắt, nên xét card đang bật, địa chỉ và route.
                         "[n for n in os.listdir('/sys/class/net') if os.path.isdir('/sys/class/net/' + n) and int(open(f'/sys/class/net/{n}/flags').read(), 16) & 1], "
                         "open('/proc/net/route').read().splitlines()[1:] + [l for f in ('if_inet6', 'ipv6_route') if os.path.exists('/proc/net/' + f) for l in open('/proc/net/' + f) if l.split()[-1] != 'lo'], "
                         "os.path.exists('/var/run/docker.sock'), [k for k in os.environ if 'TOKEN' in k or 'SECRET' in k or 'PASSWORD' in k]]))")["stdout"])
    t.check("bên trong: uid 65534, không capability, no-new-privileges, có seccomp, chỉ lo đang bật, không có route ra ngoài", who[:2] == [65534, 65534] and int(who[2][0], 16) == 0 and who[2][1:] == ["1", "2"] and who[3:5] == [["lo"], []], who[:5])
    t.check("bên trong: không có Docker socket, không có bí mật", who[5:] == [False, []], who[5:])
    for label, code, error in (
            ("gọi mạng bằng IP", "import socket; socket.create_connection(('1.1.1.1', 443), 3)", "OSError"), ("gọi mạng bằng tên miền", "import urllib.request as u; u.urlopen('https://example.com', timeout=3)", "URLError"),
            ("gọi dịch vụ nội bộ", "import socket; socket.create_connection(('postgres', 5432), 3)", "gaierror"), ("ghi hệ thống tệp gốc", "open('/etc/thu', 'w')", "Read-only file system"),
            ("chạy tệp trong /tmp", "import os; open('/tmp/a', 'w').write('#!/bin/sh\\necho hi'); os.chmod('/tmp/a', 0o755); os.execv('/tmp/a', ['a'])", "PermissionError"),
            ("ghi quá dung lượng /tmp", "open('/tmp/b', 'wb').write(b'x' * 40_000_000)", "No space left"), ("đổi sang root", "import os; os.setuid(0)", "PermissionError")):
        result = run(code)
        t.check(f"{label}: thất bại, trả đúng lỗi thật", result["exit_code"] == 1 and error in result["stderr"] and not result["timed_out"], result["stderr"].strip().splitlines()[-1:])
    t.check("ghi /tmp thì được", run("open('/tmp/a', 'w').write('x'); print(open('/tmp/a').read())")["stdout"] == "x\n")
    result = run("import os, time\nn = 0\ntry:\n  while n < 500:\n    if os.fork() == 0: time.sleep(5); os._exit(0)\n    n += 1\nexcept OSError as e: print(n, type(e).__name__, flush=True); os._exit(0)")
    t.check("tạo tiến trình bị chặn ở giới hạn pids", result["stdout"].split()[1:] == ["BlockingIOError"] and int(result["stdout"].split()[0]) < 64, result["stdout"].strip())
    result = run("b = bytearray(600_000_000); print(len(b))")
    t.check("dùng quá RAM: bị dừng, oom_killed=true", result["oom_killed"] and result["exit_code"] == 137 and not result["timed_out"], {k: result[k] for k in ("exit_code", "oom_killed", "timed_out")})
    result = run("import sys; print('a' * 300_000); print('b' * 300_000, file=sys.stderr)")
    t.check("đầu ra dài được cắt còn 4000 và 2000 ký tự", (len(result["stdout"]), len(result["stderr"])) == (4000, 2000))
    result = run("print('trước', flush=True)\nwhile True: pass")
    t.check("quá giờ: dừng sau khoảng 10 giây, exit 137, giữ phần đã in", result["timed_out"] and result["exit_code"] == 137 and 9.5 <= result["seconds"] < 14 and result["stdout"] == "trước\n", result)
    for body in ({"code": ""}, {"code": "x" * 8001}, {"code": "1", "image": "alpine"}, {"code": "1", "network": "host"}, {}):
        status = runner("POST", "/run", body, TOKEN)[0]
        t.check(f"body sai bị từ chối: {', '.join(body) or 'rỗng'}", status == 422, f"HTTP {status}")
    after = scrape()
    moved = {name: after[name] - before[name] for name in (OK, ERROR, TIMEOUT)}
    t.check("metric đếm theo kết quả", moved == {OK: 5, ERROR: 8, TIMEOUT: 1}, moved)
    t.check("mọi container tạm đã bị xóa", not leftovers(), leftovers())


def flags(t):
    """Đọc cấu hình thật của container tạm bằng docker inspect trong lúc mã đang chạy."""
    box = {}
    worker = threading.Thread(target=lambda: box.update(run("import time; time.sleep(6); print('xong')")))
    worker.start()
    ids, _ = wait_for(leftovers, 8, 0.3)
    info = json.loads(subprocess.run(["docker", "inspect", *ids], capture_output=True, text=True, check=True).stdout)[0] if ids else {}
    worker.join()
    host = info.get("HostConfig", {})
    wanted = {"NetworkMode": "none", "ReadonlyRootfs": True, "CapDrop": ["ALL"], "Privileged": False, "PidsLimit": 64, "Memory": 256 * MIB, "MemorySwap": 256 * MIB, "NanoCpus": 10**9, "IpcMode": "none", "Binds": None}
    wrong = {key: host.get(key) for key, expected in wanted.items() if host.get(key) != expected}
    t.check("docker inspect: mạng, hệ tệp, quyền, pids, RAM, CPU, mount đúng cấu hình", info and not wrong, wrong or wanted)
    t.check("docker inspect: no-new-privileges, user 65534, /tmp noexec, không mount nào", "no-new-privileges:true" in host.get("SecurityOpt", []) and info["Config"]["User"] == "65534:65534"
            and "noexec" in host["Tmpfs"]["/tmp"] and not info["Mounts"], f"{host.get('SecurityOpt')}, {host.get('Tmpfs')}")
    t.check("docker inspect: lệnh python -I -c, đúng image đã ghim, runtime khớp kết quả trả về", info["Config"]["Cmd"][:3] == ["python", "-I", "-c"] and "@sha256:" in info["Config"]["Image"] and host["Runtime"] == box["runtime"], host.get("Runtime"))
    t.check("lượt chạy đó kết thúc bình thường và đã được dọn", box["stdout"] == "xong\n" and not leftovers())


def crash(t):
    """Tắt đột ngột runner khi mã đang chạy. Lần khởi động sau phải tự dọn container bỏ lại."""
    container = containers()["sandbox-runner"]["id"]
    worker = threading.Thread(target=lambda: runner("POST", "/run", {"code": "import time; time.sleep(60)"}, TOKEN), daemon=True)
    worker.start()
    ids, _ = wait_for(leftovers, 8, 0.3)
    subprocess.run(["docker", "kill", container], capture_output=True, check=True)
    time.sleep(1)
    t.check("runner bị tắt giữa chừng: container tạm còn lại", ids and leftovers() == ids, len(ids))
    subprocess.run(["docker", "start", container], capture_output=True, check=True)
    healthy, seconds = wait_for(lambda: containers()["sandbox-runner"]["health"] == "healthy", 60, 2)
    t.check("khởi động lại: container bỏ lại đã được dọn", healthy and not leftovers(), f"{seconds:.0f} giây")
