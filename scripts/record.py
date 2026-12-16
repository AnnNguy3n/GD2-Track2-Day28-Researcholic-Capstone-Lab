"""Chạy một lệnh rồi nối đầu ra đã che bí mật vào tệp bằng chứng.

Ví dụ: python scripts/record.py evidence/cp1-core.txt make verify
"""
import subprocess
import sys
import time
from datetime import datetime

from common import ROOT, redact

target, command = ROOT / sys.argv[1], sys.argv[2:]
git = lambda *args: subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()  # noqa: E731
# Tệp bằng chứng luôn đang được ghi nên không tính là thay đổi mã.
dirty = [line for line in git("status", "--porcelain").splitlines() if not line.endswith(sys.argv[1])]

with target.open("a", encoding="utf-8") as log:
    def emit(text):
        print(text)
        log.write(text + "\n")

    if log.tell():
        emit("")
    emit("=" * 100)
    emit(f"Thời điểm : {datetime.now().astimezone():%Y-%m-%d %H:%M:%S %z}")
    emit(f"Mã nguồn  : {git('rev-parse', '--abbrev-ref', 'HEAD')} @ {git('rev-parse', '--short', 'HEAD')}"
         f" ({'CÓ THAY ĐỔI CHƯA COMMIT: ' + '; '.join(dirty) if dirty else 'không có thay đổi chưa commit'})")
    emit(f"Lệnh      : {redact(' '.join(command))}")
    emit("-" * 100)
    started = time.monotonic()
    process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for line in process.stdout:
        emit(redact(line.rstrip()))
    code = process.wait()
    emit("-" * 100)
    emit(f"Mã thoát  : {code}   Thời lượng: {time.monotonic() - started:.1f} giây")
raise SystemExit(code)
