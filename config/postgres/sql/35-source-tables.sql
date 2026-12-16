-- Ba bảng nguồn theo docs/DATA-SPEC.md. Chạy bằng postgres để nhận quyền mặc định khai báo ở 30-capstone.sql.
-- Chạy lại không đổi bảng đã có. Muốn đổi cấu trúc thì thêm tệp migration mới, không sửa CREATE TABLE ở đây.

CREATE TABLE IF NOT EXISTS crm.accounts (
    id           text PRIMARY KEY,
    display_name text NOT NULL,
    region       text NOT NULL,
    segment      text NOT NULL CHECK (segment IN ('sme', 'mid', 'enterprise')),
    status       text NOT NULL CHECK (status IN ('active', 'paused', 'pending')),
    -- Cố ý không chặn trần theo phân khúc: dòng vượt trần phải đi tới Silver để data contract của CP3 phát hiện.
    credit_vnd   bigint NOT NULL CHECK (credit_vnd >= 0),
    updated_at   timestamptz NOT NULL DEFAULT now()
);

-- Không dùng ON DELETE CASCADE: xóa khách còn đơn hàng phải báo lỗi thay vì âm thầm xóa cả đơn.
CREATE TABLE IF NOT EXISTS erp.orders (
    id         text PRIMARY KEY,
    account_id text NOT NULL REFERENCES crm.accounts (id),
    amount_vnd bigint NOT NULL CHECK (amount_vnd >= 0),
    status     text NOT NULL CHECK (status IN ('draft', 'confirmed', 'paid')),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS erp.credit_requests (
    id              text PRIMARY KEY,
    account_id      text NOT NULL REFERENCES crm.accounts (id),
    requested_vnd   bigint NOT NULL CHECK (requested_vnd > 0),
    reason          text NOT NULL,
    status          text NOT NULL CHECK (status IN ('submitted', 'approved', 'rejected')),
    idempotency_key text NOT NULL UNIQUE,
    updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS orders_account_status_time ON erp.orders (account_id, status, updated_at);
CREATE INDEX IF NOT EXISTS credit_requests_account_status_time ON erp.credit_requests (account_id, status, updated_at);

-- Dấu vết của lần nạp dữ liệu mẫu, ghi cùng transaction với dữ liệu (xem data/load.sql).
-- Nhờ bảng này, lần chạy sau biết là đã nạp và không đụng vào những dòng người dùng đã sửa hoặc xóa.
CREATE TABLE IF NOT EXISTS public.seed_load (
    only_row  boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    seed      bigint NOT NULL,
    checksum  text NOT NULL,
    accounts  integer NOT NULL,
    orders    integer NOT NULL,
    requests  integer NOT NULL,
    loaded_at timestamptz NOT NULL DEFAULT now()
);
