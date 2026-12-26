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
