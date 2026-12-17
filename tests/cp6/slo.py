"""Kiểm cấu hình Prometheus và luật SLO bằng promtool cùng phiên bản với hệ đang chạy. Không cần hệ đang chạy, không cần mạng."""
import re
import subprocess

from common import ROOT

IMAGE = "prom/prometheus:v3.5.0"


def promtool(*arguments):
    result = subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "promtool", "-w", "/w/tests/cp6", "-v", f"{ROOT}/config/prometheus:/w/config/prometheus:ro",
                             "-v", f"{ROOT}/tests/cp6:/w/tests/cp6:ro", IMAGE, *arguments], capture_output=True, text=True, timeout=120)
    return result.returncode, result.stdout + result.stderr


def check(t):
    code, output = promtool("check", "rules", "/w/config/prometheus/slo.yaml")
    t.check("promtool check rules", code == 0, " ".join(re.findall(r"\d+ rules found", output)) or output[-400:])
    # Tệp token chỉ có trong container thật, nên ở đây chỉ kiểm cú pháp. Cấu hình đầy đủ được kiểm ở phần Prometheus.
    code, output = promtool("check", "config", "--syntax-only", "/w/config/prometheus/prometheus.yml")
    t.check("promtool check config", code == 0, output if code else "đúng cú pháp")
    cases = re.findall(r"^  - name: (.+)$", (ROOT / "tests/cp6/slo_test.yaml").read_text(encoding="utf-8"), re.M)
    code, output = promtool("test", "rules", "slo_test.yaml")
    t.check("promtool test rules", code == 0 and "SUCCESS" in output, f"{len(cases)} ca với thời gian giả lập" if code == 0 else output[-1500:])
    for name in cases if code == 0 else ():
        print(f"    - {name}")
