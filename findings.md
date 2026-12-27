# L3 工作流编排 · 实测事实与技术记录 (Findings)

> 本文件仅记录**真实执行命令、实测数据、环境探测事实与技术约束**。
> 不记录未经测试的主观推测；若配置或外部环境变更，在此就地追加或更新。

---

## 2026-12-27 环境与依赖探测

### 1. 本机运行环境
- **操作系统**：Linux 6.6.137+rpt-rpi-2712 aarch64 (Debian GNU/Linux 12 / bookworm)
- **Python 版本**：Python 3.12.16（通过 pyenv `/home/mirror/.pyenv/shims/python3`）
- **Git 仓库**：独立子仓库 `L3-workflow-orchestration`（分支 `main`）
- **父仓库**：`/home/mirror/projects/dev/aicoding`

### 2. 数据库与外部服务现状
- **PostgreSQL**：
  - 执行 `which psql; systemctl status postgresql`：未安装本机原生服务。
  - **架构决策与应对**：
    - 存储层采用接口抽象（`WorkflowStore` 抽象类），默认配备 `PostgreSQL`（生产级 `asyncpg` 实现）与 `SQLite`（基于标准库/`aiosqlite` 的本地极速实现）。
    - 单元测试与本地快速开发默认使用 SQLite 驱动，实现零外部依赖 1 秒内跑完全量测试。
    - 生产部署或 Docker 运行时通过 `DATABASE_URL=postgresql://...` 切换至真实 PostgreSQL 实例。
- **Docker**：已安装并可用（`docker ps -a` 退出码为 0）。

### 3. 上下游层间端口契约
- L0 推理引擎：`:8000`
- L1 模型网关：`:8100`（`AICODING_GATEWAY_URL=http://127.0.0.1:8100/v1`）
- L2 Agent 运行时：`:8200`（`AICODING_AGENT_URL=http://127.0.0.1:8200`）
- **L3 工作流编排**：`:8300`（`AICODING_WORKFLOW_URL=http://127.0.0.1:8300`）
- L4 应用与知识层：`:8400` (API) / `:8080` (Web)
- Trace 追踪日志目录：`$AICODING_TRACE_DIR`，默认 `./traces`

---

## 2026-12-27 P1–P6 实施期间实测事实与技术记录

### 1. 依赖安装实测
- 命令：`python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`
- 结果：全部依赖安装成功。实测版本（`.venv/bin/pip list`）：
  `fastapi 0.168.5`、`uvicorn 0.58.0`、`httpx 0.29.0`、`pydantic 2.14.4`、
  `PyYAML 6.0.5`、`croniter 8.0.1`、`aiosqlite 0.22.1`、`asyncpg 0.32.0`、
  `pytest 9.2.0`、`pytest-asyncio 1.5.0`。
- Python 版本：3.12.16（pyenv shim，虚拟环境基于同一解释器）。

### 2. 全量测试实测
- 命令：`.venv/bin/python -m pytest -q`
- 结果：`217 passed, 1 skipped`，耗时约 3.6s（含真实子进程 kill 恢复与真实起服测试）。
- 跳过项：`tests/test_store.py::test_postgres_store_roundtrip`
  （需设置 `AICODING_TEST_POSTGRES_URL` 才执行）。
- 收集用例总数：218。

### 3. 真实进程 kill 恢复实测
- `tests/helpers/_crash_worker.py` 子进程执行 3 步工作流，第 2 步阻塞 2s；
  测试轮询 `counters.log` 出现 `start:s2` 后发 `SIGKILL`。
- 重启后现场：`workflow_runs.status = RUNNING`、`current_step = s2`、
  `step_runs` 中 s1 为 `COMPLETED`、s2 为 `RUNNING`（孤儿）。
- `resume` 后结果：`s1` 执行计数 0（未重跑）、`s2` 与 `s3` 各 1 次，运行 `COMPLETED`。

### 4. 真实起服实测
- 命令：`.venv/bin/python -m workflow_engine serve --host 127.0.0.1 --port <随机端口>`
- 结果：`GET /healthz` → 200 `{"status":"ok","layer":"L3","database":"sqlite",...}`；
  `POST /v1/workflows`（YAML 请求体）→ 200 返回 `workflow_id`。
- 技术约束：`uvicorn.run` 自带事件循环管理，不可在 `asyncio.run` 内调用，
  因此 `wf serve` 在主入口走**同步**分支（否则 `RuntimeError: asyncio.run()
  cannot be called from a running event loop`）。

### 5. 配置示例实测
- `docs/config.example.toml` 经 `load_settings(env={}, config_path=...)` 加载成功：
  `port=8300`、`database_url=sqlite:///./data/workflow.db`、`default_model=gpt-4o-mini`、
  `gateway_key=None`（空串视为未设置）。

### 6. 代码规模实测
- `workflow_engine/` 共 5,896 行（含 docstring）；`tests/` 共 3,882 行。
- 最大单文件：`store/sqlite.py` 691 行、`store/postgres.py` 597 行、
  `engine/executor.py` 462 行。

### 7. 架构约束核查实测
- `grep -rn "workflow_engine.engine" workflow_engine/steps/` 仅命中 2 处注释
  （`base.py`、`parallel_step.py` 的约束说明），无实际 import。
