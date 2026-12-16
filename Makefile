# Viết cho GNU Make 3.81 có sẵn trên macOS. Logic nằm trong scripts/ để dễ kiểm tra.
PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
PROFILES ?= core agents
export PROFILES

.DEFAULT_GOAL := help
.PHONY: help init-env models up verify test test-restart db-init status stop

help: ## Liệt kê các lệnh
	@awk -F ':.*## ' '/^[a-z-]+:.*## /{printf "  make %-13s %s\n", $$1, $$2}' Makefile

init-env: ## Sinh hoặc bổ sung bí mật còn thiếu trong .env
	@$(PYTHON) scripts/init_env.py

models: ## Tải model embedding vào ./models (bỏ qua nếu đã đủ)
	@$(PYTHON) scripts/fetch_model.py

up: ## Dựng hệ thống và chờ sẵn sàng. Không cần LLM: make up PROFILES="core data"
	@$(PYTHON) scripts/up.py

verify: ## Kiểm tra CP1, không gọi API tính phí
	@$(PYTHON) tests/cp1/run.py verify

test: ## Test tích hợp CP1, gọi LLM một lần (SKIP_CHAT=1 để bỏ). Chưa phải 10 case của CP7
	@$(PYTHON) tests/cp1/run.py test

test-restart: ## Kiểm tra dữ liệu, key và model còn nguyên sau stop rồi up
	@$(PYTHON) tests/cp1/run.py restart

db-init: ## Áp lại role và quyền Postgres, không xóa dữ liệu
	@$(PYTHON) scripts/compose.py run --rm postgres-init

status: ## Trạng thái container và RAM đang dùng
	@$(PYTHON) scripts/compose.py status

stop: ## Dừng container, giữ nguyên volume
	@$(PYTHON) scripts/compose.py stop
