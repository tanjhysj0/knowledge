.PHONY: help start stop restart test unit-test e2e-test install install-backend install-frontend deps-pull deps-up docker-build docker-up docker-down docker-logs services-up services-down

# 本机原生运行时目录：存放本地后端/前端进程的 PID 与日志（已 gitignore）。
RUN_DIR := .run

# 第三方依赖镜像：仅这些跑在 docker 里；后端/前端在本机原生运行。
# 镜像已存在则直接 docker run，不存在则 docker pull 后再 run。
DEPS_IMAGES := pgvector/pgvector:pg16 michaelf34/infinity:0.0.75

# Default target
help:
	@echo "Available targets:"
	@echo "  make start           - 第三方依赖跑 docker，后端/前端本机原生 build + 启动"
	@echo "  make stop            - 停止本机后端/前端 + 删除 docker 容器"
	@echo "  make restart         - stop 后再 start"
	@echo "  make install         - 安装全部本机依赖（后端 pip + 前端 npm）"
	@echo "  make install-backend - Install backend dependencies"
	@echo "  make install-frontend - Install frontend dependencies"
	@echo "  make test            - Run all tests (unit + e2e)"
	@echo "  make unit-test       - Run backend unit tests (pytest)"
	@echo "  make e2e-test        - Run frontend E2E tests (Playwright)"
	@echo "  make docker-up       - 全容器模式：构建并启动完整栈（postgres/embedding/backend/frontend）"
	@echo "  make docker-down     - 全容器模式：停止完整栈"
	@echo "  make docker-logs     - Tail logs of all services"
	@echo "  make docker-build    - Build all images only"
	@echo "  make services-up     - Alias of docker-up"
	@echo "  make services-down   - Alias of docker-down"

# Install all dependencies
install: install-backend install-frontend
	@echo "All dependencies installed"

# Install backend dependencies
install-backend:
	cd backend && python3 -m pip install -r requirements.txt -q

# Install frontend dependencies
install-frontend:
	cd frontend && npm install

# Run all tests
test: unit-test e2e-test

# Run backend unit tests
unit-test:
	cd backend && python3 -m pytest tests/ -v --cov=app --cov-report=term-missing

# Run frontend E2E tests (Playwright)
# 默认串行（--workers=1）以避免跨文件会话/文档状态污染。如需开启并行可
# 用 `make test E2E_WORKERS=N`。
ifndef E2E_WORKERS
E2E_WORKERS := 1
endif
e2e-test:
	cd frontend && npx playwright test --workers=$(E2E_WORKERS)

# 第三方依赖镜像缺失时先拉取，已存在则直接复用（不重复 pull）。
deps-pull:
	@for img in $(DEPS_IMAGES); do \
		if docker image inspect $$img >/dev/null 2>&1; then \
			echo "[deps] image present: $$img"; \
		else \
			echo "[deps] pulling missing image: $$img"; \
			docker pull $$img; \
		fi; \
	done

# 仅启动第三方依赖容器（postgres / embedding）。后端/前端不在此启动，
# 由 start 目标在本机原生拉起。
deps-up: deps-pull
	docker compose up -d postgres embedding

# 启动全栈：第三方依赖（postgres/embedding）跑 docker；后端/前端在本机
# 原生 build + 运行。启动前先清理已有 docker 容器，避免端口 8000/8080 被
# 全容器模式的旧容器占用。端口已占用时跳过重复启动，保证幂等。
# 所有路径用 $(CURDIR) 绝对定位，避免子 shell 内 cd 造成的工作目录漂移。
start:
	@set -e; \
	echo "[start] clearing existing docker containers..."; \
	docker compose down; \
	echo "[start] bringing up third-party deps in docker..."; \
	$(MAKE) deps-up; \
	echo "[start] ensuring local app dependencies (install only if missing)..."; \
	python3 -c "import uvicorn, fastapi" >/dev/null 2>&1 || $(MAKE) install-backend; \
	[ -d frontend/node_modules ] || $(MAKE) install-frontend; \
	mkdir -p $(CURDIR)/$(RUN_DIR); \
	echo "[start] starting backend natively (:8000)..."; \
	if lsof -ti:8000 >/dev/null 2>&1; then \
		echo "  backend already running on :8000, skip"; \
	else \
		(cd backend && nohup python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000 > $(CURDIR)/$(RUN_DIR)/backend.log 2>&1 & echo $$! > $(CURDIR)/$(RUN_DIR)/backend.pid); \
		echo "  backend started (pid $$(cat $(CURDIR)/$(RUN_DIR)/backend.pid)); log -> $(RUN_DIR)/backend.log"; \
	fi; \
	echo "[start] starting frontend natively (:5173)..."; \
	if lsof -ti:5173 >/dev/null 2>&1; then \
		echo "  frontend already running on :5173, skip"; \
	else \
		(cd frontend && nohup npm run dev > $(CURDIR)/$(RUN_DIR)/frontend.log 2>&1 & echo $$! > $(CURDIR)/$(RUN_DIR)/frontend.pid); \
		echo "  frontend started (pid $$(cat $(CURDIR)/$(RUN_DIR)/frontend.pid)); log -> $(RUN_DIR)/frontend.log"; \
	fi; \
	echo ""; \
	echo "========================================"; \
	echo "  Stack started."; \
	echo "  前端首页   : http://localhost:5173/"; \
	echo "  后端 API   : http://localhost:8000/"; \
	echo "  API 文档   : http://localhost:8000/docs"; \
	echo "  健康检查   : http://localhost:8000/health"; \
	echo "  进程日志   : $(RUN_DIR)/backend.log, $(RUN_DIR)/frontend.log"; \
	echo "  停止服务   : make stop"; \
	echo "========================================"

# 停止全部服务：先结束本机后端/前端进程（按端口兜底，避免 PID 漂移或
# npm→vite 子进程残留），再 docker compose down 删除容器（不加 -v，
# 保留 postgres_data 卷中的文档/会话/模型配置）。
stop:
	@echo "[stop] stopping native backend (:8000)..."; \
	pids=$$(lsof -ti:8000 2>/dev/null || true); \
	[ -n "$$pids" ] && kill $$pids 2>/dev/null || true; \
	echo "[stop] stopping native frontend (:5173)..."; \
	pids=$$(lsof -ti:5173 2>/dev/null || true); \
	[ -n "$$pids" ] && kill $$pids 2>/dev/null || true; \
	rm -rf $(CURDIR)/$(RUN_DIR); \
	echo "[stop] removing docker containers..."; \
	docker compose down; \
	echo "[stop] all services stopped."

# 重启：先全量停止，再启动。
restart:
	$(MAKE) stop
	$(MAKE) start

# 全容器模式（旧）：构建全部镜像。依赖链 postgres → embedding → backend →
# frontend 由 compose 健康检查（condition: service_healthy）保证，无连接竞态。
docker-build:
	docker compose build

# 全容器模式：构建并启动完整栈（一条命令）。
docker-up:
	docker compose up -d --build

# 全容器模式：停止完整栈。
docker-down:
	docker compose down

# Tail logs of all services
docker-logs:
	docker compose logs -f

# 兼容旧目标（全容器模式别名）
services-up: docker-up
services-down: docker-down
