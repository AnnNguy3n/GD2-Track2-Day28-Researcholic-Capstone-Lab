#!/bin/bash
# Nạp dữ liệu mẫu vào capstone đúng một lần. Chạy trong container có psql, với:
#   /seed       : thư mục data/ của repo          /seed-data : đầu ra của data/generate.py
#   DATA_SEED   : seed người dùng yêu cầu, để trống nghĩa là giữ seed đang có trong database
# Không bao giờ xóa hay ghi đè dòng đã có.
set -euo pipefail
fail() { echo "seed-load: LỖI: $*" >&2; exit 1; }
export PGDATABASE=${PGDATABASE:-capstone}  # test nạp vào database tạm qua biến này
sql() { psql -X -qAt -v ON_ERROR_STOP=1 "$@"; }

cd /seed-data
sha256sum --check --strict --quiet SHA256SUMS || fail "tệp dữ liệu không khớp SHA256SUMS. Sinh lại bằng make seed-data."
seed=$(cat SEED)
if [[ -n ${DATA_SEED:-} ]]; then
    [[ $DATA_SEED =~ ^[0-9]{1,18}$ ]] || fail "DATA_SEED phải có từ 1 đến 18 chữ số"
    DATA_SEED=$((10#$DATA_SEED))
fi
checksum=$(sha256sum SHA256SUMS | cut -d' ' -f1)
[ -z "${DATA_SEED:-}" ] || [ "$DATA_SEED" = "$seed" ] || fail "DATA_SEED=$DATA_SEED nhưng tệp dữ liệu thuộc seed $seed."

loaded=$(sql -F ' ' -c "SELECT seed, checksum FROM public.seed_load")
if [ -n "$loaded" ]; then
    read -r loaded_seed loaded_checksum <<< "$loaded"
    if [ "$loaded_seed" != "$seed" ] && [ -n "${DATA_SEED:-}" ]; then
        fail "database đang chứa seed $loaded_seed, không nạp chồng seed $seed." \
             "Giữ dữ liệu hiện tại: bỏ DATA_SEED hoặc đặt DATA_SEED=$loaded_seed." \
             "Muốn seed $seed: make stop rồi dựng môi trường riêng bằng COMPOSE_PROJECT_NAME=day28-seed$seed make up DATA_SEED=$seed."
    fi
    if [ "$loaded_seed" = "$seed" ] && [ "$loaded_checksum" != "$checksum" ]; then
        echo "seed-load: CẢNH BÁO: seed $seed trong database được sinh bằng phiên bản cũ của data/generate.py, giữ nguyên."
    fi
    echo "seed-load: đã có dữ liệu seed $loaded_seed, không nạp lại"
    exit 0
fi

# Chưa có dấu nạp mà bảng đã có dòng: dữ liệu do ai đó nhập tay hoặc khôi phục dở. Không đoán, không tự xóa.
counts=$(sql -F ' ' -c "SELECT (SELECT count(*) FROM crm.accounts), (SELECT count(*) FROM erp.orders), (SELECT count(*) FROM erp.credit_requests)")
[ "$counts" = "0 0 0" ] || fail "bảng nguồn đã có dữ liệu nhưng không có dấu nạp trong public.seed_load" \
    "(accounts, orders, credit_requests = $counts). Kiểm tra và xử lý các dòng này trước, script không tự xóa."

rows() { echo $(($(wc -l < "$1") - 1)); }
# --single-transaction: lỗi ở bất kỳ bước nào thì không còn lại dòng nào.
sql --single-transaction -v seed="$seed" -v checksum="$checksum" -v accounts="$(rows accounts.csv)" \
    -v orders="$(rows orders.csv)" -v requests="$(rows credit_requests.csv)" -f /seed/load.sql \
    || fail "nạp không thành công, toàn bộ transaction đã được hủy"
echo "seed-load: đã nạp seed $seed: $(rows accounts.csv) khách, $(rows orders.csv) đơn, $(rows credit_requests.csv) yêu cầu hạn mức"
