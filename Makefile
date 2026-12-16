# Viết cho GNU Make 3.81 có sẵn trên macOS. Logic nằm trong scripts/ để dễ kiểm tra.
PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
PROFILES ?= core data agents
# Để trống: hệ mới dùng seed mặc định trong data/generate.py, hệ đã có dữ liệu thì giữ seed đang có.
DATA_SEED ?=
export PROFILES DATA_SEED

.DEFAULT_GOAL := help
.PHONY: help init-env models up verify test test-restart db-init status stop \
        seed-data seed-load register-cdc test-cdc test-snapshot

help: ## Liệt kê các lệnh
	@awk -F ':.*## ' '/^[a-z-]+:.*## /{printf "  make %-13s %s\n", $$1, $$2}' Makefile

init-env: ## Sinh hoặc bổ sung bí mật còn thiếu trong .env
	@$(PYTHON) scripts/init_env.py

models: ## Tải model embedding vào ./models (bỏ qua nếu đã đủ)
	@$(PYTHON) scripts/fetch_model.py

up: ## Dựng hệ thống và chờ sẵn sàng. Không cần LLM: make up PROFILES="core data"
	@$(PYTHON) scripts/up.py

# Chạy hết cả hai bộ rồi mới trả mã lỗi, để lỗi ở CP1 không che kết quả của CP2.
verify: ## Kiểm tra từng chặng đã làm (CP1, CP2), không gọi API tính phí
	@status=0; $(PYTHON) tests/cp1/run.py verify || status=1; $(PYTHON) tests/cp2/run.py verify || status=1; exit $$status

test: ## Test tích hợp CP1 và CP2, gọi LLM một lần (SKIP_CHAT=1 để bỏ). Chưa phải 10 case của CP7
	@status=0; $(PYTHON) tests/cp1/run.py test || status=1; $(PYTHON) tests/cp2/run.py test || status=1; exit $$status

test-restart: ## Kiểm tra dữ liệu, key, model và CDC còn nguyên sau stop rồi up
	@$(PYTHON) tests/cp2/run.py restart

test-cdc: ## Chỉ kiểm CP2, chạy được với PROFILES="core data"
	@status=0; $(PYTHON) tests/cp2/run.py verify || status=1; $(PYTHON) tests/cp2/run.py test || status=1; exit $$status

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
