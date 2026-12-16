-- Bản Gold đã công bố, do bước publish ghi bằng role ingest. agent_app chỉ đọc.
-- Quyền lấy từ quyền mặc định của schema serving trong 30-capstone.sql, nên tệp này phải chạy bằng postgres.
CREATE TABLE IF NOT EXISTS serving.account_features (
    account_id           text PRIMARY KEY,
    display_name         text NOT NULL,
    region               text NOT NULL,
    segment              text NOT NULL,
    status               text NOT NULL,
    credit_vnd           bigint NOT NULL,
    confirmed_orders     bigint NOT NULL,  -- chỉ đếm đơn status = 'confirmed', theo docs/CP0.md
    confirmed_total_vnd  bigint NOT NULL,
    open_credit_requests bigint NOT NULL,  -- yêu cầu status = 'submitted'
    gold_version         bigint NOT NULL,  -- phiên bản Delta của gold/account_facts
    published_at         timestamptz NOT NULL
);
