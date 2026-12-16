#!/bin/bash
# Áp toàn bộ SQL theo thứ tự. Mọi tệp chạy lại được nên không cần volume rỗng và không xóa dữ liệu.
# Chạy tự động trong service postgres-init ở mỗi lần make up, hoặc thủ công bằng make db-init.
set -euo pipefail
cd "$(dirname "$0")/sql"

run() { PGOPTIONS='-c client_min_messages=warning' psql -X -q -v ON_ERROR_STOP=1 -d "$1" -f "$2"; }

run postgres 10-roles.sql
run postgres 20-databases.sql
run capstone 30-capstone.sql
run capstone 35-source-tables.sql
run capstone 40-credit-requests.sql
run capstone 50-publication.sql
run capstone 60-serving.sql
echo "postgres-init: đã áp role, database, bảng nguồn, quyền, publication và bảng serving"
