"""Gọi docker compose với đủ profile. Dùng cho make status, stop và db-init."""
import subprocess
import sys

from common import ENV_FILE, compose, containers, die

if not ENV_FILE.exists():
    die("chưa có .env. Chạy make up trước.")

if sys.argv[1:] != ["status"]:
    raise SystemExit(compose(*sys.argv[1:]).returncode)

found = containers()
if not found:
    print("Chưa có container nào của project.")
    raise SystemExit(0)
running = [info["id"] for info in found.values() if info["status"] == "running"]
usage = {}
if running:
    stats = subprocess.run(["docker", "stats", "--no-stream", "--no-trunc", "--format", "{{.ID}}\t{{.MemUsage}}", *running],
                           capture_output=True, text=True, check=True)
    usage = dict(line.split("\t") for line in stats.stdout.splitlines())
print(f"{'SERVICE':<16}{'TRẠNG THÁI':<22}{'RAM / GIỚI HẠN':<24}CỔNG HOST")
for name, info in sorted(found.items()):
    state = f"{info['status']} ({info['health'] or 'mã ' + str(info['exit'])})"
    ports = ", ".join(f"{b['HostIp']}:{b['HostPort']}" for binds in (info["ports"] or {}).values() for b in binds)
    print(f"{name:<16}{state:<22}{usage.get(info['id'], '-'):<24}{ports or '-'}")
