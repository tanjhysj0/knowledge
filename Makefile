.PHONY: help start stop restart test unit-test e2e-test lint lint-backend lint-frontend eval-install eval-smoke eval-retrieval eval-rag eval-prepare-hf eval-db install install-backend install-frontend deps-pull deps-up docker-build docker-up docker-down docker-logs services-up services-down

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
	@echo "  make lint            - Run all linters (backend Ruff + frontend ESLint)"
	@echo "  make lint-backend    - Run backend lint (Ruff)"
	@echo "  make lint-frontend   - Run frontend lint (ESLint)"
	@echo "  make unit-test       - Run backend unit tests (pytest)"
	@echo "  make e2e-test        - Run frontend E2E tests (Playwright)"
	@echo "  make eval-install    - Install isolated eval deps (datasets/ir_measures/TruLens)"
	@echo "  make eval-smoke      - Offline eval smoke check (no DB, no dataset download)"
	@echo "  make eval-retrieval  - Run retrieval eval; pass EVAL_ARGS=\"--format beir --dataset <dir>\""
	@echo "  make eval-rag        - Run real streaming RAG eval; pass EVAL_ARGS=\"--dataset <golden.json>\""
	@echo "  make eval-prepare-hf - Export a HuggingFace dataset to BEIR dir; pass EVAL_ARGS"
	@echo "  make eval-db         - Create the isolated eval database (EVAL_ARGS)"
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

# 静态检查：后端 Ruff + 前端 ESLint，只输出报告不修改代码。
# 用 -k 保证前后端都会跑完并各自输出报告，任一项有问题时整体仍返回非零。
lint:
	$(MAKE) -k lint-backend lint-frontend

# 后端 Ruff 检查（排除 .venv-eval / uploads / 评测产物，见 backend/pyproject.toml）。
lint-backend:
	cd backend && ruff check .

# 前端 ESLint 检查（配置见 frontend/eslint.config.js）。
lint-frontend:
	cd frontend && npm run lint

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

# 评测参数：通过 make eval-retrieval / eval-rag EVAL_ARGS="..." 传入。
EVAL_ARGS ?=
EVAL_VENV := backend/.venv-eval
EVAL_PYTHON := $(EVAL_VENV)/bin/python
EVAL_DEPS_STAMP := $(EVAL_VENV)/.installed

# TruLens OpenAI 适配器要求 openai<2，与生产 openai>=2 隔离到独立环境。
eval-install: $(EVAL_DEPS_STAMP)

$(EVAL_DEPS_STAMP): backend/requirements-eval.txt
	python3 -m venv --system-site-packages $(EVAL_VENV)
	$(EVAL_PYTHON) -m pip install -r backend/requirements-eval.txt -q
	SSL_CERT_FILE=$$(python3 -c 'import certifi; print(certifi.where())') \
		$(EVAL_PYTHON) -m nltk.downloader -d $(EVAL_VENV)/nltk_data punkt_tab
	touch $@

# 离线自检：只跑评测单测 + 数据集干跑，不连库、不下载公开数据。
eval-smoke: eval-install
	cd backend && .venv-eval/bin/python -m pytest tests/test_eval_*.py -q
	cd backend && .venv-eval/bin/python -m eval.cli retrieve --format beir --dataset tests/fixtures/eval/tiny_beir --dry-run

# 检索层公开数据集评测（默认 dense / bm25 / 混合）。
eval-retrieval: eval-install
	cd backend && .venv-eval/bin/python -m eval.cli retrieve $(EVAL_ARGS)

# 真实 RAGService 流式端到端评测（禁止 MockLLM）。
# 主进程沿用生产依赖；仅 TruLens 子进程使用 OpenAI 1.x 的隔离环境。
eval-rag: eval-install
	cd backend && SSL_CERT_FILE=$$(python3 -c 'import certifi; print(certifi.where())') \
		NLTK_DATA=.venv-eval/nltk_data TRULENS_JUDGE_PYTHON=.venv-eval/bin/python \
		python3 -m eval.cli rag $(EVAL_ARGS)

# 从 HuggingFace 导出 C-MTEB/BEIR 数据集到 BEIR 目录。
eval-prepare-hf: eval-install
	cd backend && .venv-eval/bin/python -m eval.cli prepare-hf $(EVAL_ARGS)

# 在目标库执行内联迁移（默认业务库 docqa，评测语料以 source=eval 隔离）。
eval-db:
	cd backend && python3 -m eval.cli init-db $(EVAL_ARGS)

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
