"""Tải model embedding vào ./models. Phiên bản, kích thước và SHA-256 của từng tệp ghim trong manifest."""
import hashlib
import json
import subprocess

from common import ROOT, die

MANIFEST = json.loads((ROOT / "config" / "litellm" / "embedding-model.json").read_text())
MODEL_DIR = ROOT / "models" / MANIFEST["repo"].split("/")[1]


def intact(path, expected):
    if not path.is_file() or path.stat().st_size != expected["size"]:
        return False
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest() == expected["sha256"]


def ensure_model():
    """Chỉ tải tệp thiếu hoặc sai mã băm. Trả mô tả ngắn."""
    missing = [name for name, expected in MANIFEST["files"].items() if not intact(MODEL_DIR / name, expected)]
    if not missing:
        return f"đã đủ {len(MANIFEST['files'])} tệp, không tải lại"
    total = sum(MANIFEST["files"][name]["size"] for name in missing) / 2**20
    print(f"Tải {len(missing)} tệp ({total:.0f} MiB) của {MANIFEST['repo']} @ {MANIFEST['revision'][:12]}")
    for name in missing:
        target = MODEL_DIR / name
        part = target.with_name(target.name + ".part")
        target.parent.mkdir(parents=True, exist_ok=True)
        url = f"https://huggingface.co/{MANIFEST['repo']}/resolve/{MANIFEST['revision']}/{name}"
        # Tải ra tệp .part rồi mới đổi tên, nên lần tải bị ngắt không bao giờ bị nhầm là model đủ.
        command = ["curl", "-fsSL", "--retry", "3", "--connect-timeout", "20", "--speed-limit", "1024",
                   "--speed-time", "60", "-o", str(part), url]
        if subprocess.run(command).returncode:
            die(f"không tải được {name}. Kiểm tra mạng rồi chạy lại make models.")
        if not intact(part, MANIFEST["files"][name]):
            part.unlink()
            die(f"{name} tải về sai mã SHA-256, đã bỏ. Chạy lại make models.")
        part.replace(target)
        print(f"  ✓ {name}")
    return f"đã tải {len(missing)} tệp, đúng SHA-256"


if __name__ == "__main__":
    print(f"Model embedding: {ensure_model()}")
