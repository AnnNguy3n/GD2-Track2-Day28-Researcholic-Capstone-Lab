"""Sinh dữ liệu CRM/ERP hư cấu. Cùng seed luôn cho cùng từng byte, kể cả trên máy và bản Python khác.

    python data/generate.py --seed 28 --out .work/seed-data

Kết quả: accounts.csv, orders.csv, credit_requests.csv, SEED và SHA256SUMS (data/load.sh kiểm tệp này trước khi nạp).
Chỉ dùng thư viện chuẩn, Python 3.11 trở lên.
"""
import argparse
import csv
import hashlib
import io
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_SEED = 28
N_ACCOUNTS, N_ORDERS, N_REQUESTS = 200, 2000, 300
MILLION = 1_000_000
CREDIT_CAP = {"sme": 400 * MILLION, "mid": 2_000 * MILLION, "enterprise": 10_000 * MILLION}

# Mốc "hôm nay" của bộ dữ liệu. Không đọc đồng hồ máy, nên muốn dữ liệu mới hơn thì đổi hằng số này.
VN = timezone(timedelta(hours=7))
AS_OF = datetime(2026, 12, 15, 18, 0, tzinfo=VN)
HISTORY_DAYS = 365

COLUMNS = {
    "accounts": ("id", "display_name", "region", "segment", "status", "credit_vnd", "updated_at"),
    "orders": ("id", "account_id", "amount_vnd", "status", "updated_at"),
    "credit_requests": ("id", "account_id", "requested_vnd", "reason", "status", "idempotency_key", "updated_at"),
}

# Giá trị -> số khách. Tổng mỗi bảng phải bằng N_ACCOUNTS, nhờ vậy seed nào cũng đủ 8 vùng và 3 phân khúc.
REGIONS = {
    "Đông Bắc Bộ": 16, "Tây Bắc Bộ": 10, "Đồng bằng sông Hồng": 46, "Bắc Trung Bộ": 18,
    "Duyên hải Nam Trung Bộ": 24, "Tây Nguyên": 14, "Đông Nam Bộ": 48, "Đồng bằng sông Cửu Long": 24,
}
SEGMENTS = {"sme": 124, "mid": 56, "enterprise": 20}
ACCOUNT_STATUS = {"active": 170, "paused": 18, "pending": 12}
REQUEST_STATUS = {"submitted": 80, "approved": 130, "rejected": 90}

# (bước, từ, đến) tính theo triệu đồng
CREDIT_STEPS = {"sme": (10, 50, 400), "mid": (50, 400, 2_000), "enterprise": (500, 2_000, 10_000)}
ORDER_STEPS = {"sme": (1, 3, 60), "mid": (5, 20, 300), "enterprise": (10, 100, 1_500)}
ORDER_WEIGHT = {"sme": 1.0, "mid": 2.2, "enterprise": 4.5}

LEGAL_FORMS = ("Công ty TNHH", "Công ty Cổ phần", "Công ty TNHH MTV")
INDUSTRIES = ("Thương mại", "Dịch vụ Văn phòng", "Thiết bị Giáo dục", "Xây dựng", "Vận tải", "Dược phẩm", "Nông sản",
              "Công nghệ", "Du lịch", "In ấn", "Nội thất", "May mặc", "Thủy sản", "Bao bì")
NAME_FIRST = ("An", "Bảo", "Cát", "Đại", "Đông", "Gia", "Hải", "Hoàng", "Hưng", "Khải", "Kim", "Lam", "Long", "Minh",
              "Nam", "Ngọc", "Phú", "Phương", "Quang", "Sơn", "Tân", "Thái", "Thiên", "Trường", "Việt", "Vĩnh")
NAME_SECOND = ("An", "Bình", "Châu", "Cường", "Đạt", "Điền", "Giang", "Hà", "Khang", "Khánh", "Lộc", "Nguyên", "Phát",
               "Phong", "Quân", "Tâm", "Thành", "Thịnh", "Thủy", "Tiến", "Tín", "Toàn", "Vinh", "Vượng", "Xuân")

REASONS = {
    "submitted": ("Cần nhập thêm máy in và mực cho chi nhánh mới", "Chuẩn bị trang bị bàn ghế cho văn phòng mở rộng",
                  "Dự kiến tăng đơn hàng trong quý tới", "Gộp nhu cầu mua sắm của nhiều phòng ban",
                  "Trúng gói cung cấp thiết bị, cần đặt hàng trước"),
    "approved": ("Thanh toán đúng hạn nhiều kỳ liên tiếp, đề nghị nâng hạn mức", "Bổ sung hạn mức cho hợp đồng khung hằng năm",
                 "Thay mới máy tính cho toàn bộ nhân viên", "Nhu cầu văn phòng phẩm tăng ổn định"),
    "rejected": ("Xin nâng hạn mức khi còn đơn chưa thanh toán", "Mức đề nghị cao hơn nhiều so với doanh số mua hàng",
                 "Chưa bổ sung báo cáo tài chính theo yêu cầu", "Khách mới, chưa đủ lịch sử mua hàng"),
}


class Rng:
    """Chỉ dựa vào random.random(), hàm duy nhất Python cam kết giữ nguyên chuỗi số qua các phiên bản."""

    def __init__(self, seed):
        self._random = random.Random(seed).random

    def below(self, n):
        return int(self._random() * n)

    def pick(self, items):
        return items[self.below(len(items))]

    def weighted(self, weights):
        """weights: {giá trị: trọng số}."""
        point = self._random() * sum(weights.values())
        for value, weight in weights.items():
            point -= weight
            if point < 0:
                return value
        return value

    def shuffled(self, items):
        items = list(items)
        for i in range(len(items) - 1, 0, -1):
            j = self.below(i + 1)
            items[i], items[j] = items[j], items[i]
        return items

    def spread(self, quotas):
        return self.shuffled(value for value, count in quotas.items() for _ in range(count))

    def vnd(self, step, low, high):
        """Số tiền tròn theo bước, từ low đến high triệu đồng."""
        return (low + step * self.below((high - low) // step + 1)) * MILLION

    def moment(self, oldest, newest=0):
        """Một thời điểm trong giờ làm việc, cách AS_OF từ newest đến oldest ngày, tránh Chủ nhật."""
        day = AS_OF - timedelta(days=newest + self.below(oldest - newest + 1))
        if day.weekday() == 6:
            day -= timedelta(days=1)
        return day.replace(hour=8 + self.below(9), minute=self.below(60), second=self.below(60))


def timestamp(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_accounts(rng):
    brands = rng.shuffled(f"{a} {b}" for a in NAME_FIRST for b in NAME_SECOND if a != b)
    columns = zip(brands, rng.spread(REGIONS), rng.spread(SEGMENTS), rng.spread(ACCOUNT_STATUS))
    return [{
        "id": f"C-{1001 + i}",
        "display_name": f"{rng.pick(LEGAL_FORMS)} {rng.pick(INDUSTRIES)} {brand}",
        "region": region, "segment": segment, "status": status,
        "credit_vnd": rng.vnd(*CREDIT_STEPS[segment]),
        "updated_at": rng.moment(HISTORY_DAYS),
    } for i, (brand, region, segment, status) in enumerate(columns)]


def make_orders(rng, accounts):
    # Khách pending chưa được duyệt nên chưa có đơn. Khách paused chỉ có đơn cũ.
    buyers = {a["id"]: a for a in accounts if a["status"] != "pending"}
    weights = {a["id"]: ORDER_WEIGHT[a["segment"]] * (0.5 + rng.below(100) / 100) for a in buyers.values()}
    orders = []
    for _ in range(N_ORDERS):
        account = buyers[rng.weighted(weights)]
        moment = rng.moment(HISTORY_DAYS, 60 if account["status"] == "paused" else 0)
        # Đơn càng cũ càng có khả năng đã thanh toán.
        recent = AS_OF - moment < timedelta(days=30)
        status = rng.weighted({"draft": 30, "confirmed": 50, "paid": 20} if recent else {"draft": 4, "confirmed": 16, "paid": 80})
        amount = min(rng.vnd(*ORDER_STEPS[account["segment"]]), account["credit_vnd"])
        orders.append({"account_id": account["id"], "amount_vnd": amount, "status": status, "updated_at": moment})
    orders.sort(key=lambda row: row["updated_at"])  # sort ổn định, nên trùng giờ vẫn giữ thứ tự sinh
    return [{"id": f"O-{10001 + i}", **row} for i, row in enumerate(orders)]


def make_requests(rng, accounts, seed):
    """requested_vnd là tổng hạn mức mới mà khách đề nghị, không phải phần tăng thêm."""
    active = [a for a in accounts if a["status"] == "active"]
    room = {a["id"]: CREDIT_CAP[a["segment"]] - a["credit_vnd"] for a in active}
    # Mỗi khách có tối đa một yêu cầu đang chờ.
    waiting = rng.shuffled(a for a in active if room[a["id"]] > 0)
    requests = []
    for status in rng.spread(REQUEST_STATUS):
        if status == "submitted":
            account = waiting.pop()
        elif status == "rejected":
            account = rng.pick([a for a in active if room[a["id"]] > 0])
        else:
            account = rng.pick(active)
        step, low, _ = CREDIT_STEPS[account["segment"]]
        current = account["credit_vnd"] // MILLION
        if status == "approved":  # đã duyệt thì hạn mức hiện tại không thấp hơn mức từng đề nghị
            requested = rng.vnd(step, low, current)
        else:
            requested = rng.vnd(step, current + step, CREDIT_CAP[account["segment"]] // MILLION)
        requests.append({
            "account_id": account["id"], "requested_vnd": requested, "reason": rng.pick(REASONS[status]), "status": status,
            "updated_at": rng.moment(20) if status == "submitted" else rng.moment(HISTORY_DAYS, 21),
        })
    requests.sort(key=lambda row: row["updated_at"])
    rows = []
    for i, row in enumerate(requests):
        request_id = f"R-{1001 + i}"
        key = hashlib.sha256(f"day28:{seed}:{request_id}".encode()).hexdigest()[:32]
        rows.append({"id": request_id, **row, "idempotency_key": f"seed-{key}"})
    return rows


def generate(seed):
    """{tên bảng: danh sách dòng}, theo thứ tự khóa ngoại."""
    rng = Rng(seed)
    accounts = make_accounts(rng)
    return {"accounts": accounts, "orders": make_orders(rng, accounts), "credit_requests": make_requests(rng, accounts, seed)}


def to_csv(table, rows):
    """UTF-8 không BOM, xuống dòng LF, thời gian UTC. Không phụ thuộc locale hay hệ điều hành."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(COLUMNS[table])
    for row in rows:
        writer.writerow([timestamp(row[c]) if c == "updated_at" else row[c] for c in COLUMNS[table]])
    return buffer.getvalue().encode("utf-8")


def build(seed):
    """{tên tệp: nội dung bytes}."""
    files = {f"{table}.csv": to_csv(table, rows) for table, rows in generate(seed).items()}
    files["SEED"] = f"{seed}\n".encode()
    files["SHA256SUMS"] = "".join(f"{hashlib.sha256(files[n]).hexdigest()}  {n}\n" for n in sorted(files)).encode()
    return files


def write(seed, out):
    """Ghi tệp tạm rồi đổi tên. SHA256SUMS ghi cuối, nên dừng giữa chừng thì bước nạp sẽ phát hiện sai checksum."""
    out.mkdir(parents=True, exist_ok=True)
    files = build(seed)
    for name, content in files.items():
        temporary = out / f".{name}.tmp"
        temporary.write_bytes(content)
        os.replace(temporary, out / name)
    return files


def parse_seed(text):
    # random.Random coi -5 và 5 là cùng seed nên chỉ nhận số không âm.
    if not (text.isascii() and text.isdigit() and len(text) <= 18):
        raise argparse.ArgumentTypeError("seed phải là số nguyên không âm, tối đa 18 chữ số")
    return int(text)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seed", type=parse_seed, default=DEFAULT_SEED, help=f"mặc định {DEFAULT_SEED}")
    parser.add_argument("--out", type=Path, required=True, help="thư mục ghi kết quả")
    options = parser.parse_args()
    written = write(options.seed, options.out)
    print(f"Seed {options.seed}, ghi vào {options.out}")
    for name in ("accounts.csv", "orders.csv", "credit_requests.csv"):
        content = written[name]
        rows = content.count(b"\n") - 1
        print(f"  {name:<20} {rows:>5} dòng  {len(content):>7} byte  sha256 {hashlib.sha256(content).hexdigest()}")
