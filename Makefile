# Viết cho GNU Make 3.81 có sẵn trên macOS. Logic nằm trong scripts/ để dễ kiểm tra.
PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
PROFILES ?= core data agents observability
# Để trống: hệ mới dùng seed mặc định trong data/generate.py, hệ đã có dữ liệu thì giữ seed đang có.
DATA_SEED ?=
export PROFILES DATA_SEED

.DEFAULT_GOAL := help
.PHONY: help init-env models up verify test test-restart db-init status stop \
        seed-data seed-load register-cdc test-cdc test-snapshot test-lakehouse test-recovery \
        verify-gateway test-gateway test-a2a-live verify-agent test-agent agent-case agent-cost \
        test-slo verify-observability test-observability test-observability-recovery test-observability-live

help: ## Liệt kê các lệnh
	@awk -F ':.*## ' '/^[a-z0-9-]+:.*## /{printf "  make %-28s %s\n", $$1, $$2}' Makefile

init-env: ## Sinh hoặc bổ sung bí mật còn thiếu trong .env
	@$(PYTHON) scripts/init_env.py

models: ## Tải model embedding vào ./models (bỏ qua nếu đã đủ)
	@$(PYTHON) scripts/fetch_model.py

up: ## Dựng hệ thống và chờ sẵn sàng. Không cần LLM: make up PROFILES="core data"
	@$(PYTHON) scripts/up.py

# Chạy hết các bộ rồi mới trả mã lỗi, để lỗi ở chặng trước không che kết quả của chặng sau.
verify: ## Kiểm tra từng chặng đã làm (CP1 đến CP6), không gọi API tính phí
	@status=0; for cp in cp1 cp2 cp3 cp4 cp5 cp6; do $(PYTHON) tests/$$cp/run.py verify || status=1; done; exit $$status

test: ## Test tích hợp CP1 đến CP6, gọi LLM một lần (SKIP_CHAT=1 để bỏ). Chưa phải 10 case của CP7
	@status=0; for cp in cp1 cp2 cp3 cp4 cp5 cp6; do $(PYTHON) tests/$$cp/run.py test || status=1; done; exit $$status

test-restart: ## Kiểm tra dữ liệu, key, model, CDC, Gold và chỉ mục còn nguyên sau stop rồi up
	@$(PYTHON) tests/cp3/run.py restart

test-cdc: ## Chỉ kiểm CP2, chạy được với PROFILES="core data"
	@status=0; $(PYTHON) tests/cp2/run.py verify || status=1; $(PYTHON) tests/cp2/run.py test || status=1; exit $$status

test-lakehouse: ## Chỉ kiểm CP3, chạy được với PROFILES="core data" (khi đó bỏ qua phần tài liệu)
	@status=0; $(PYTHON) tests/cp3/run.py verify || status=1; $(PYTHON) tests/cp3/run.py test || status=1; exit $$status

verify-gateway: ## Kiểm nhanh CP4, chỉ đọc, khoảng nửa phút
	@$(PYTHON) tests/cp4/run.py verify

test-gateway: ## Kiểm CP4 đầy đủ. Có ghi vài yêu cầu thử vào ERP, không gọi LLM tính phí
	@status=0; $(PYTHON) tests/cp4/run.py verify || status=1; $(PYTHON) tests/cp4/run.py test || status=1; exit $$status

test-a2a-live: ## Gửi MỘT câu hỏi tới research-agent bằng LLM thật, có tính phí. SKIP_CHAT=1 thì không gọi
	@$(PYTHON) tests/cp4/run.py live

verify-agent: ## Kiểm nhanh CP5, chỉ đọc, không gọi LLM
	@$(PYTHON) tests/cp5/run.py verify

test-agent: ## Kiểm CP5 đầy đủ với mô hình mô phỏng, miễn phí. Có ghi vài yêu cầu thử vào ERP rồi xóa
	@status=0; $(PYTHON) tests/cp5/run.py verify || status=1; $(PYTHON) tests/cp5/run.py test || status=1; exit $$status

agent-case: ## Chạy MỘT ca chấp nhận bằng LLM thật, CÓ TÍNH PHÍ: make agent-case CASE=4 SKIP_CHAT=0
	@$(PYTHON) tests/cp5/run.py case $(CASE)

agent-cost: ## Chi tiêu LLM của agent-api và research-agent theo sổ của LiteLLM
	@$(PYTHON) tests/cp5/run.py cost

test-slo: ## Kiểm luật SLO bằng promtool với thời gian giả lập, vài giây, không cần hệ đang chạy
	@$(PYTHON) tests/cp6/run.py slo

verify-observability: ## Kiểm nhanh CP6, chỉ đọc: target, luật, dashboard, Langfuse
	@$(PYTHON) tests/cp6/run.py verify

test-observability: ## Kiểm CP6 bằng lưu lượng thật, không gọi LLM tính phí, không dừng dịch vụ nào
	@status=0; $(PYTHON) tests/cp6/run.py verify || status=1; $(PYTHON) tests/cp6/run.py test || status=1; exit $$status

test-observability-recovery: ## Diễn tập dừng pipeline khoảng 16 phút trên project test riêng, xem cảnh báo bật rồi tắt
	@$(PYTHON) tests/cp6/run.py recovery

test-observability-live: ## MỘT lượt /chat bằng LLM thật, CÓ TÍNH PHÍ, chỉ chạy khi đặt SKIP_CHAT=0
	@$(PYTHON) tests/cp6/run.py live

test-recovery: ## Diễn tập lỗi giữa chừng của CP3, có dừng dịch vụ trong lúc chạy
	@$(PYTHON) tests/cp3/run.py recovery

test-snapshot: ## So snapshot với PostgreSQL. Chỉ đúng ngay sau lần up đầu tiên
	@$(PYTHON) tests/cp2/run.py first

db-init: ## Áp lại role, bảng, quyền và publication, không xóa dữ liệu
	@$(PYTHON) scripts/compose.py run --rm postgres-init

seed-data: ## Sinh dữ liệu mẫu vào .work/seed-data. Đổi seed: make seed-data DATA_SEED=99
	@$(PYTHON) data/generate.py --out .work/seed-data $(if $(DATA_SEED),--seed "$$DATA_SEED")

seed-load: seed-data ## Nạp dữ liệu mẫu nếu database chưa có. Không ghi đè dữ liệu cũ
	@$(PYTHON) scripts/compose.py run --rm seed-load

register-cdc: ## Đăng ký lại connector Debezium và chờ CDC chạy
	@$(PYTHON) scripts/compose.py run --rm register-cdc

status: ## Trạng thái container và RAM đang dùng
	@$(PYTHON) scripts/compose.py status

stop: ## Dừng container, giữ nguyên volume
	@$(PYTHON) scripts/compose.py stop
