# L3 工作流编排 · 架构约定

> 本文是 **L3 代码与模块结构的约束与架构规范**，不是临时草稿。目标边界见 `BOUNDARY.md`；层间契约见父仓库 `docs/integration.md`。
> 任何新增模块必须对应到本文划分的层级与职责中，严格遵守单向依赖方向与可验证原则。

---

## 1. 业务目标与系统上下文

L3 工作流编排引擎（`L3-workflow-orchestration`）定位为**让 Agent 任务可持久化、可恢复、可审批的工作流引擎**。
在 AICoding 全局分层体系中，L3 处于业务逻辑与 Agent 运行时的粘合中枢：

```
                    ┌───────────────────────────┐
                    │ L4 应用与知识层 (:8400)    │
                    └─────────────┬─────────────┘
                                  │ HTTP /v1/workflows, /v1/runs
                                  ▼
┌──────────────────────────────────────────────────────────────────┐
│ L3 工作流编排引擎 (:8300)                                         │
│                                                                  │
│  DSL 解析 ──▶ 状态机调度 ──▶ 步骤执行 ──▶ Checkpoint 持久化      │
│     ▲              │              │                 │            │
│     │              │              ├─▶ LLM 步骤      │ (PostgreSQL│
│   YAML/JSON    恢复/重试/审批     ├─▶ Agent 步骤    │  / SQLite) │
│   Workflow        HITL            ├─▶ Tool(幂等)    │            │
│                                   ├─▶ Condition     ▼            │
│                                   └─▶ Parallel ──▶ Trace JSONL   │
└────────────────────────────┬──────────────┬──────────────────────┘
                             │              │
       HTTP /v1/runs         │              │ HTTP /v1/chat/completions
                             ▼              ▼
           ┌──────────────────────┐   ┌───────────────────────────┐
           │ L2 Agent 运行时      │   │ L1 模型网关 (:8100)       │
           │ (:8200)              │   │                           │
           └──────────────────────┘   └───────────────────────────┘
```

---

## 2. 分层与依赖拓扑

```
workflow_engine/__main__.py / cli.py     CLI 入口（check / run / serve / resume / approve）
        │
        ▼
workflow_engine/api/                     HTTP 协议层（FastAPI :8300）
  app.py                                 create_app / lifespan / GET /healthz
  workflows.py                           POST /v1/workflows, GET /v1/workflows/{id}
  runs.py                                POST /v1/workflows/{id}/runs, GET /v1/runs/{id}, export
  approvals.py                           POST /v1/runs/{id}/approvals/{step_id}
  schedules.py                           POST /v1/schedules, GET /v1/schedules
        │
        ▼
workflow_engine/engine/service.py        WorkflowService：对外核心服务门面（单点协调）
        │
        ├──────────────▶ workflow_engine/engine/executor.py     工作流执行驱动器（单次 run 步进调度）
        │                        │
        │                        ├─▶ workflow_engine/engine/state_machine.py 状态机转移逻辑
        │                        ├─▶ workflow_engine/engine/recovery.py      断点恢复与重放逻辑
        │                        ├─▶ workflow_engine/parser/                 DSL 解析与条件求值
        │                        │     ├── yaml_parser.py                    YAML/JSON 加载与 DAG 校验
        │                        │     └── expression.py                     安全表达式求值器
        │                        │
        │                        └─▶ workflow_engine/steps/                  步骤执行器体系
        │                              ├── base.py                           StepContext / StepExecutor 协议
        │                              ├── llm_step.py                       调用 L1 (/v1/chat/completions)
        │                              ├── agent_step.py                     调用 L2 (/v1/runs)
        │                              ├── tool_step.py                      本地/HTTP 工具调用（挂载幂等层）
        │                              ├── approval_step.py                  人工审批挂起与决策消费
        │                              ├── condition_step.py                 条件分支计算与跳转
        │                              └── parallel_step.py                  并行分支调度与汇总
        │
        ├──────────────▶ workflow_engine/scheduler/cron.py      Cron 定时调度器
        ├──────────────▶ workflow_engine/idempotency/manager.py 幂等管理器（键生成、检查与锁定）
        ├──────────────▶ workflow_engine/store/                 持久化层（PostgreSQL 主存储 + SQLite 双适配）
        │                  ├── base.py                          WorkflowStore 协议定义
        │                  ├── postgres.py                      PostgreSQL 实现（生产/Durable 标准）
        │                  └── sqlite.py                        SQLite 实现（免外部服务单测/本地单机）
        ├──────────────▶ workflow_engine/trace.py               JSONL Trace 写入（L3 事件契约）
        ├──────────────▶ workflow_engine/config.py              TOML + env 配置（Pydantic 强校验）
        └──────────────▶ workflow_engine/models/                纯数据模型定义（无外部依赖）
                           ├── workflow.py                      工作流定义模型（WorkflowSpec, StepSpec 等）
                           ├── execution.py                     运行状态模型（WorkflowRun, StepRun 等）
                           └── approval.py                      审批交互模型（ApprovalRequest 等）
```

### 单向依赖约束

1. **上层调用下层，严禁逆向与跨层依赖**：
   - `api/` 仅依赖 `engine/service.py`、`models/`、`config.py`，不直接操作数据库、不直接发 HTTP 请求调用 L1/L2。
   - `engine/` 编排 `steps/`、`store/`、`trace.py`、`idempotency/`，但 `steps/` **不得 import** `engine/`。
   - `steps/` 仅依赖基础抽象协议（`StepContext`、`models/`、HTTP 客户端），是完全可插拔的执行单元。
   - `models/` 为纯数据结构，**严禁 import 任何业务模块**。
   - `store/` 负责状态持久化，返回普通 dataclass/pydantic 模型，不引入执行引擎逻辑。
2. **同步/异步边界**：
   - 所有 I/O 操作（HTTP 客户端调用、FastAPI 路由、PostgreSQL 存储、并行步骤执行）统一使用 `async/await`。
   - 表达式解析与内存状态机计算为同步纯函数，隔离在子模块内部。

---

## 3. 核心设计机制

### 3.1 工作流与步骤状态机

工作流生命周期由严格的状态机驱动，状态非法转换抛出 `InvalidStateTransitionError`：

```
WorkflowRun 状态流转：
  [PENDING] ──▶ [RUNNING] ──▶ [COMPLETED]
                   │   ▲
                   │   │ approve / resume
                   ▼   │
                [SUSPENDED] (等待人工审批)
                   │
                   ├──▶ [FAILED] (重试耗尽 / 致命异常 / reject 终态)
                   └──▶ [CANCELLED] (外部人工取消)

StepRun 状态流转：
  [PENDING] ──▶ [RUNNING] ──▶ [COMPLETED]
                   │   ▲
                   │   │ retry
                   ▼   │
                [WAITING_APPROVAL] ──▶ [REJECTED] / [COMPLETED]
                   │
                   ├──▶ [FAILED]
                   └──▶ [SKIPPED] (条件分支未命中)
```

### 3.2 Durable Checkpointing 与断点恢复

1. **Step-level Checkpoint**：
   - 步骤执行前：持久化 `StepRun(status="RUNNING", started_at=now)`；
   - 步骤完成后：在同一事务中持久化 `StepRun(status="COMPLETED", output=..., finished_at=now)` 以及更新 `WorkflowRun(context=...)`；
   - 审批挂起前：持久化 `StepRun(status="WAITING_APPROVAL")`，`WorkflowRun(status="SUSPENDED")`。
2. **崩溃恢复流程（Recovery）**：
   - 进程重启后，通过 CLI 或 API 调用 `resume(run_id)`；
   - 引擎从 Store 读取 `WorkflowRun` 的已完成步骤清单与全局上下文；
   - 严格跳过已处于 `COMPLETED` / `SKIPPED` 状态的步骤；
   - 对处于 `RUNNING` 状态的孤儿步骤（崩溃前正在运行）：
     - 若具备幂等键，向幂等管理器查询是否已有执行结果；
     - 若未完成，根据重试策略判定为重跑或进入失败待恢复。

### 3.3 幂等性设计（Idempotency）

- **幂等键生成规则**：`idem_<run_id>_<step_id>_<attempt>`，或支持步骤显式配置模板引用（如 `{{ input.order_id }}`）。
- **副作用拦截**：
  - 工具调用与外部请求前，必须先调用 `idempotency_manager.acquire(key)`；
  - 若命中已完成记录（`COMPLETED`），直接返回存储的输出，不产生二次网络 I/O；
  - 若键处于 `PENDING` 且未超时，抛出并发冲突或等待重拾；
  - 执行完成后调用 `idempotency_manager.commit(key, output)`。

### 3.4 人工审批（HITL - Human In The Loop）

- 当执行到类型为 `approval` 的步骤时：
  1. 引擎计算审批所需的上下文及提示信息；
  2. 记录 `ApprovalRequest`，步骤转为 `WAITING_APPROVAL`，工作流转为 `SUSPENDED`；
  3. 引擎保存检查点并安全退出执行循环，释放工作线程/连接；
  4. 外部通过 `POST /v1/runs/{run_id}/approvals/{step_id}` 提交 `{"decision":"approve"|"reject", "comment":"..."}`；
  5. 引擎接收审批决策：
     - 若 `approve`：步骤置为 `COMPLETED`，唤醒工作流继续执行下一跳；
     - 若 `reject`：步骤置为 `REJECTED`，若步骤配置了 `reject_target` 则跳转到拒绝分支，否则工作流以 `FAILED` 结束。

### 3.5 条件分支与表达式安全（Condition）

- 避免 `eval()` 代码执行漏洞；
- 采用受限 AST / 安全表达式引擎，仅支持：
  - 属性访问：`steps.step_1.output.score >= 80`
  - 逻辑运算：`and`, `or`, `not`, `==`, `!=`, `<`, `<=`, `>`, `>=`
  - 基础类型：布尔、数值、字符串字面量。

### 3.6 并行执行（Parallel）

- 步骤类型 `parallel` 包含子步骤组（`branches`）；
- 使用 `asyncio.gather(*[execute_branch(b) for b in branches])` 并发执行；
- 支持分支隔离上下文，汇聚后合并到主流程上下文。

---

## 4. 存储模型与契约

支持双存储驱动（统一满足 `WorkflowStore` 接口）：
1. **PostgreSQL**（默认生产方案）：基于 `asyncpg`，具备事务与连接池；
2. **SQLite**（轻量开发方案）：基于标准库或 `aiosqlite`，单文件/内存秒级建表，供单元测试和无外部服务环境使用。

### 核心表结构

完整的 6 表双 DDL（SQLite `TEXT`/`INTEGER` 与 PostgreSQL `JSONB`/`BOOLEAN` 对照）、
索引现状、字段枚举与 Checkpoint 事务语义见 [`docs/reference/database-schema.md`](docs/reference/database-schema.md)。

1. `workflows`：`id`, `name`, `version`, `spec_json`, `created_at`, `updated_at`
2. `workflow_runs`：`run_id`, `workflow_id`, `workflow_name`, `status`, `context_json`, `current_step`, `error`, `trace_id`, `spec_json`, `created_at`, `started_at`, `finished_at`
3. `step_runs`：`step_run_id`, `run_id`, `step_id`, `step_type`, `status`, `attempt`, `input_json`, `output_json`, `error`, `next_step`, `started_at`, `finished_at`
4. `approvals`：`approval_id`, `run_id`, `step_id`, `title`, `prompt`, `payload_json`, `decision`, `comment`, `approver`, `created_at`, `resolved_at`
5. `idempotency_records`：`idempotency_key`, `run_id`, `step_id`, `status`, `output_json`, `error`, `created_at`, `expires_at`
6. `schedules`：`schedule_id`, `workflow_id`, `cron_expr`, `is_active`, `input_json`, `last_run_at`, `next_run_at`, `created_at`

索引：仅 `idx_step_runs_run(step_runs.run_id)`。

---

## 5. Trace 契约（对齐父仓库 `docs/integration.md`）

L3 运行时按规范向 `$AICODING_TRACE_DIR/trace.jsonl` 输出事件：
- `kind = "workflow_run"`：工作流启动/结束，标记整体状态与总耗时；
- `kind = "workflow_step"`：每个步骤的执行耗时、重试次数、输入输出摘要；
- `kind = "approval"`：记录审批动作、决策与耗时。
所有事件必须贯穿 `trace_id` 与合法的 `span_id` / `parent_id` 调用树。
