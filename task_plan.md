# L3 工作流编排 · 实施规划 (Task Plan)

> 本文档按阶段（P0–P6）规划 L3 工作流编排引擎的完整构建步骤。
> 阶段目标紧扣 `BOUNDARY.md` 与 `ARCHITECTURE.md`，每阶段必须满足明确的交付物与验收标准（DoD）。

---

## 阶段规划概览

| 阶段 | 目标概述 | 核心交付物 | 预计成果 |
|---|---|---|---|
| **P0** | 架构制定与工程初始化 | `ARCHITECTURE.md`, `CONVENTIONS.md`, `pyproject.toml`, `requirements.txt` | 骨架完备，规范锁定 |
| **P1** | 基础设施与存储持久化层 | `config.py`, `models/`, `store/` (PostgreSQL/SQLite), `trace.py` | 具备表结构与双存储适配，Trace 可落盘 |
| **P2** | 工作流 DSL 解析与步骤体系 | `parser/`, `steps/` (llm/tool/agent/condition), `idempotency/` | DSL 强校验，四类步骤可独立运行，幂等防护生效 |
| **P3** | 核心状态机驱动与人工审批 (HITL) | `engine/state_machine.py`, `engine/executor.py`, `steps/approval_step.py` | 串行推进、异常重试与审批挂起唤醒闭环 |
| **P4** | Durable 断点恢复与并发步骤 | `engine/recovery.py`, `steps/parallel_step.py`, 崩溃恢复测试集 | kill 恢复从断点继续、已完成不重跑、并行分支汇聚 |
| **P5** | Cron 调度器、REST API 与 CLI | `api/` (8300端口), `cli.py` (`wf`), `scheduler/cron.py` | 完整 REST API 与 CLI 闭环，支持定时运行与导出 |
| **P6** | 综合验收、设计文档与串联打通 | 核心设计文档、端到端集成测试、验收证据报告 | 满足 `BOUNDARY.md` 全部验收标准，全绿交付 |

---

## P0: 架构制定与工程初始化

### 目标
完成代码架构、文档架构设计与工程化文件初始化，确立依赖与测试环境。

### 任务清单
- [x] 制定并编写 `ARCHITECTURE.md`（模块划分、依赖单向约束、数据模型设计、状态机规范）。
- [x] 制定并编写 `CONVENTIONS.md`（代码风格、测试要求、Diátaxis 文档要求、DoD 标准）。
- [x] 制定并编写 `docs/README.md`（知识库四象限全景索引）。
- [x] 初始化 `task_plan.md`、`findings.md`、`progress.md`。
- [x] 创建工程依赖文件 `pyproject.toml`、`requirements.txt`、`pytest.ini`、`.gitignore`。
- [x] 初始化代码仓库规范与 P0 交付物。

### 验收标准 (DoD)
- `.venv/bin/python -m pytest` 可被正常调用。
- `git status` 无未纳管的多余临时文件。

---

## P1: 基础设施与存储持久化层

### 目标
实现配置加载、强类型数据模型、统一事件追踪、以及 PostgreSQL + SQLite 双驱动持久化层。

### 任务清单
- [x] **配置模块** (`workflow_engine/config.py`)：
  - 加载环境变量与可选 TOML 配置文件；
  - 覆盖配置项：服务端口（默认 8300）、数据库 URL（PostgreSQL 与 SQLite fallback）、L1/L2 服务 URL、Trace 路径；
  - Pydantic 模型严格校验。
- [x] **数据模型** (`workflow_engine/models/`)：
  - `workflow.py`：工作流与步骤定义 DSL 数据类（`WorkflowSpec`, `StepSpec`, `RetryPolicy` 等）；
  - `execution.py`：运行实例与检查点数据类（`WorkflowRun`, `StepRun`, `RunStatus`, `StepStatus`）；
  - `approval.py`：审批交互模型（`ApprovalRequest`, `ApprovalDecision`）；
  - `schedule.py`：定时调度模型。
- [x] **追踪模块** (`workflow_engine/trace.py`)：
  - 实现标准 `TraceWriter`，支持 `workflow_run`、`workflow_step`、`approval` 等事件类型；
  - 支持 `X-Trace-Id` 穿透传递与 JSONL 追加写入。
- [x] **持久化存储层** (`workflow_engine/store/`)：
  - `base.py`：定义抽象存储接口 `WorkflowStore`（含 CRUD、状态更新、事务检查点写入）；
  - `sqlite.py`：基于 SQLite 的开箱即用实现（适用于无 PG 环境的极速单测与本地开发）；
  - `postgres.py`：基于 `asyncpg` 的生产级 PostgreSQL 实现（满足 Durable 强一致持久化要求）；
  - 数据表创建、Schema 自动化初始化。
- [x] **测试覆盖**：
  - `tests/test_config.py`：测试环境变量覆盖与非法配置校验；
  - `tests/test_trace.py`：测试 JSONL 字段完整性与 trace_id 传递；
  - `tests/test_store.py`：测试 SQLite 与 PostgreSQL（条件测试）的保存、查询、并发更新状态原子性。

### 验收标准 (DoD)
- Store 单元测试全绿，能够完整持久化并回读运行状态与上下文。
- Trace 正确写入指定目录，且格式符合层间契约。

---

## P2: 工作流 DSL 解析、步骤体系与幂等机制

### 目标
构建工作流 DSL 加载校验器、表达式求值器、幂等管理器以及基础步骤执行器。

### 任务清单
- [x] **DSL 解析与校验** (`workflow_engine/parser/`)：
  - `yaml_parser.py`：解析 YAML/JSON，自动转换变量引用；DAG 依赖拓扑校验与循环依赖检测；
  - `expression.py`：受限安全 AST 表达式求值，用于条件跳转判定（禁止 `eval`，只允许比较与逻辑运算）。
- [x] **幂等管理器** (`workflow_engine/idempotency/manager.py`)：
  - 幂等键生成规则（结合 `run_id`、`step_id` 与参数摘要）；
  - 键状态管理（`PENDING`、`COMPLETED`、`FAILED`）；
  - 缓存已有步骤执行结果，防止相同操作多次产生副作用。
- [x] **步骤执行器基类与环境** (`workflow_engine/steps/base.py`)：
  - 定义 `StepContext`（包含当前全局变量、上游步骤输出、trace 标识等）；
  - 定义 `StepExecutor` 异步协议接口 `async def execute(context: StepContext) -> StepOutput`。
- [x] **各类具体步骤实现**：
  - `llm_step.py`：调用 L1 模型网关（`/v1/chat/completions`）；
  - `tool_step.py`：本地工具或 HTTP 工具执行，集成幂等拦截机制；
  - `agent_step.py`：调用 L2 Agent 运行时（`/v1/runs`），传递 trace_id 与任务参数；
  - `condition_step.py`：计算条件表达式，决定下一跳目标步骤（`next_step`）。
- [x] **测试覆盖**：
  - `tests/test_parser.py`：合法 YAML 解析、非法结构报错、循环依赖检测；
  - `tests/test_expression.py`：常见条件表达式的安全求值单测；
  - `tests/test_idempotency.py`：重复调用时幂等命中与缓存返回校验；
  - `tests/test_steps.py`：Stub 环境下各步骤调用验证。

### 验收标准 (DoD)
- 错误语法的 YAML 会被明确拒绝并指出行号/原因。
- 幂等管理器在遇到重复调用时能直接复用先前结果且无额外副作用。

---

## P3: 核心状态机驱动与人工审批 (HITL)

### 目标
实现工作流步进执行驱动器、状态转移守卫、重试退避机制与人工审批挂起流程。

### 任务清单
- [x] **状态机守卫** (`workflow_engine/engine/state_machine.py`)：
  - 严格定义工作流状态（`PENDING/RUNNING/SUSPENDED/COMPLETED/FAILED/CANCELLED`）转换矩阵；
  - 严格定义步骤状态（`PENDING/RUNNING/WAITING_APPROVAL/COMPLETED/FAILED/SKIPPED`）转换矩阵。
- [x] **人工审批步骤** (`workflow_engine/steps/approval_step.py`)：
  - 触发审批时，生成 `ApprovalRequest`，挂起当前运行（置为 `SUSPENDED` / `WAITING_APPROVAL`）；
  - 接收外部审批决定（`approve` / `reject`），若 approve 则完成该步骤并继续，若 reject 则走拒绝分支或失败。
- [x] **执行引擎与驱动器** (`workflow_engine/engine/executor.py`)：
  - 步骤串行推进：拓扑排序或显式 `next` 跳转；
  - 步骤前/后原子 Checkpoint 落库；
  - 异常捕获与重试机制（支持固定退避与指数退避，超出 `max_retries` 标记为 `FAILED`）；
  - 遇到 `approval` 步骤时自动保存状态并退出执行循环。
- [x] **工作流服务门面** (`workflow_engine/engine/service.py`)：
  - 聚合 `WorkflowStore`, `TraceWriter`, `WorkflowExecutor`；
  - 提供注册工作流、启动运行、提交审批、查询状态等顶层 API。
- [x] **测试覆盖**：
  - `tests/test_state_machine.py`：合法流转通过，非法流转抛异常；
  - `tests/test_executor.py`：从头到尾完成一个 3 步工作流；
  - `tests/test_approval.py`：验证执行到审批步骤时挂起；提交 approve 成功继续完成；提交 reject 成功触发拒绝分支；
  - `tests/test_retry.py`：注入失败步骤，验证按次数重试并在超限后停机。

### 验收标准 (DoD)
- 人工审批工作流在审批步必定暂停释放线程，审批注入后能正确唤醒继续。
- 失败步骤重试机制符合配置预期。

---

## P4: Durable 断点恢复机制与并行步骤

### 目标
实现进程被 kill/崩溃后的断点恢复（Resume）机制，以及支持多分支简单并行。

### 任务清单
- [ ] **断点恢复管理器** (`workflow_engine/engine/recovery.py`)：
  - 检测处于未完成状态的 `WorkflowRun`；
  - 恢复全局运行上下文（从已有步骤输出回填上下文）；
  - 跳过已经 `COMPLETED` / `SKIPPED` 的步骤；
  - 孤儿步骤（崩溃时处于 `RUNNING` 的步骤）重新评估或基于幂等键重拾；
  - 支持从失败状态人工介入重跑（retry failed step）。
- [ ] **并行步骤执行器** (`workflow_engine/steps/parallel_step.py`)：
  - 支持 `parallel` 步骤类型，包含多个独立分支（branches）；
  - 使用 `asyncio.gather` 并发执行多个分支步骤；
  - 汇聚各分支执行结果并统一保存检查点。
- [ ] **恢复测试集** (`tests/test_durable_recovery.py`)：
  - 模拟在第 2 步成功、第 3 步执行中时直接抛异常或模拟进程崩溃；
  - 重新初始化服务实例并触发 `resume(run_id)`；
  - **断言**：第 1、2 步不被重复执行，执行直接从第 3 步继续，最终工作流标记为完成。
- [ ] **并行测试集** (`tests/test_parallel.py`)：
  - 验证多分支并发调度正确性及异常处理。

### 验收标准 (DoD)
- 模拟 kill 进程崩溃断点续跑测试 100% 通过（满足 `BOUNDARY.md` 第一项验收标准）。
- 并行步骤能够正确并发且结果汇总无误。

---

## P5: Cron 定时调度、REST API 与 CLI 工具

### 目标
完成对外接口层交付：8300 端口 REST API、命令行工具 `wf`、以及基于 cron 表达式的定时任务。

### 任务清单
- [ ] **Cron 调度器** (`workflow_engine/scheduler/cron.py`)：
  - 基于 `croniter` 实现调度计划计算与定时触发驱动；
  - 支持注册、激活、暂停定时任务。
- [ ] **FastAPI 接口层** (`workflow_engine/api/`)：
  - `app.py`：FastAPI 应用构建、生命周期管理、`GET /healthz`；
  - `workflows.py`：`POST /v1/workflows`、`GET /v1/workflows`；
  - `runs.py`：`POST /v1/workflows/{id}/runs`、`GET /v1/runs/{run_id}`、`GET /v1/runs/{run_id}/export`；
  - `approvals.py`：`POST /v1/runs/{run_id}/approvals/{step_id}`；
  - `schedules.py`：`POST /v1/schedules`、`GET /v1/schedules`。
- [ ] **命令行界面** (`workflow_engine/cli.py` & `__main__.py`)：
  - `wf check`：环境检查（数据库连接、L1/L2 可达性校验）；
  - `wf run <workflow.yaml>`：本地运行工作流并打印执行轨迹；
  - `wf serve`：启动 8300 端口 HTTP API 服务；
  - `wf resume <run_id>`：断点续跑指定运行实例；
  - `wf approve <run_id> <step_id> --decision approve|reject`：命令行处理审批；
  - `wf export <run_id>`：导出执行明细。
- [ ] **测试覆盖**：
  - `tests/test_api.py`：使用 FastAPI TestClient 全量测试 API 接口、状态码与异常响应；
  - `tests/test_cli.py`：测试 CLI 命令调用；
  - `tests/test_scheduler.py`：测试 Cron 计划解析与触发记录。

### 验收标准 (DoD)
- 服务在 8300 端口提供全部契约接口，健康检查返回 200。
- CLI 可独立运行指定 YAML 工作流文件。

---

## P6: 综合验收、设计文档与串联冒烟

### 目标
完成核心设计文档，完善示例用例，执行全量端到端验收与真实/Mock 串联冒烟。

### 任务清单
- [ ] **交付核心设计文档**：
  - `docs/explanation/state-machine.md`（状态机设计、恢复逻辑）；
  - `docs/explanation/persistence.md`（持久化模型、Checkpoint 机制）；
  - `docs/explanation/idempotency.md`（幂等设计、副作用隔离）；
  - `docs/reference/workflow-spec.md`（工作流定义 DSL 完整规范）；
  - `docs/config.example.toml`（配置全项示例）。
- [ ] **示例工作流定义** (`examples/workflows/`)：
  - `examples/workflows/simple_llm_tool.yaml`：LLM 调用 + 工具调用工作流；
  - `examples/workflows/hitl_approval.yaml`：带人工审批的人机协同工作流；
  - `examples/workflows/parallel_research.yaml`：多分支并行调研工作流；
  - `examples/workflows/durable_retry.yaml`：包含模拟失败与自动重试的工作流。
- [ ] **综合验收与端到端测试** (`tests/test_e2e_integration.py`)：
  - 逐项核对 `BOUNDARY.md` 的 6 项验收标准（持久化、幂等、重试、审批、定时、记录）；
  - 输出验收证据到 `docs/project_report.md`。
- [ ] **最终整理**：
  - 更新 `README.md`，提供清晰的项目说明、快速启动指南与架构图；
  - 清理调试产物，确保 `git status` 干净，完成全阶段 Commit。

### 验收标准 (DoD)
- 全部单元测试与集成测试 100% 通过。
- 满足 `BOUNDARY.md` 的所有交付物与验收指标。
