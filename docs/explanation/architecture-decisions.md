# 系统架构与层间协作考量

> 对应实现：整个 `workflow_engine/` 包；约束见 `ARCHITECTURE.md` 与 `CONVENTIONS.md`。
> 本文解释关键架构取舍，尤其是"为什么不直接用现成工作流框架"。

---

## 1. 为什么自研极简引擎

候选方案与取舍：

| 方案 | 优点 | 不采用的原因 |
|---|---|---|
| **Temporal** | 工业级 Durable、成熟的重试与信号机制 | 需独立 server + 专用 SDK，运维重；其核心是事件溯源 + 确定性重放，学习与调试成本高；MVP 只需"step-level checkpoint + 恢复" |
| **Airflow / Prefect** | DAG 调度成熟、生态完整 | 面向批处理数据管道，秒级/分钟级调度粒度；不提供"运行内人工审批挂起 + API 唤醒"的一等公民语义；引入调度器进程与元数据库 |
| **LangChain / LangGraph** | LLM 编排方便 | 高层抽象隐藏状态，Durable 与审批语义弱；`CONVENTIONS.md` 明确禁止引入高层重型框架 |
| **Celery** | 任务队列成熟 | 面向异步任务分发，不提供工作流状态机与 checkpoint；依赖 broker |

L3 的 MVP 边界只有七条（YAML 定义、Durable、断点续跑+幂等、重试、审批、cron、记录）。
这些机制的核心并不复杂：

- **状态机**：6+7 个状态的转换矩阵（约 40 条边）→ 一个 `frozenset` 矩阵即可；
- **Checkpoint**：两次 SQL 写入封装成事务 → `checkpoint(run, step_run)`；
- **恢复**：读库 + 跳转链遍历（不重放历史）→ 约 40 行；
- **审批**：`status=SUSPENDED` + `approvals` 表 + CAS 更新 → 无锁无队列；
- **幂等**：`idempotency_records` 表 + `acquire/commit/fail` → 约 80 行。

自研的总代码量（不含测试）约 3.5k 行，换来：**零外部进程依赖、状态与 SQL 完全可见、
测试 1 秒内跑完、任何一步失败都能直接读库定位**。这正是"极简与透明"的价值。

---

## 2. 分层与单向依赖

```
cli.py / __main__.py          入口（同步 serve 分支 + asyncio.run 其它命令）
      │
api/ (FastAPI)                协议层：路由 + 错误结构 + 依赖注入 create_app
      │                        仅依赖 engine/service、models、config（不直接摸 Store）
engine/service.py             WorkflowService 门面（协调 Store/Executor/Trace/Scheduler）
      │
engine/executor.py    ────────▶ engine/state_machine.py（纯函数守卫）
      │                ───────▶ engine/recovery.py（读库分析）
      │                ───────▶ parser/（YAML/JSON + 表达式 + 模板）
      │                ───────▶ steps/（可插拔执行器，通过 StepContext 注入依赖）
      │                ───────▶ store/（PostgreSQL 持久化）、trace.py、idempotency/
      ▼
models/（纯数据，零业务依赖）
```

### 关键约束与落点

| 约束 | 如何落地 | 如何验证 |
|---|---|---|
| `steps/` 不得 import `engine/` | 并行分支通过 `StepContext.branch_runner` 回调注入；审批挂起通过 `StepOutput.status = WAITING_APPROVAL` 交由引擎处理 | `grep -rn "workflow_engine.engine" workflow_engine/steps/` 仅注释命中 |
| `models/` 零业务依赖 | 只 import `pydantic` 与标准库 | 无 import 业务模块 |
| `api/` 不直接操作 DB / 发 HTTP | 路由内只调 `app.state.service.*`，通过 `create_app(service=...)` 注入 | API 测试用 `TestClient` + 独立 service |
| 同步/异步边界 | 所有 I/O `async/await`；表达式求值与状态机守卫为同步纯函数 | — |

---

## 3. 与 L1 / L2 的边界切分

| 关注点 | L3（本层） | L1 模型网关 | L2 Agent 运行时 |
|---|---|---|---|
| 职责 | 编排、状态、持久化、审批、调度 | 模型路由/鉴权/限流/计费 | ReAct 循环、MCP 工具执行 |
| `llm` 步骤 | 发 `POST /v1/chat/completions`，解析 content/usage | 返回 OpenAI 兼容响应 | — |
| `agent` 步骤 | 发 `POST /v1/runs`，透传 `trace_id` | — | 执行多轮并返回 `final_answer` |
| `tool` 步骤 | 本地工具或任意 HTTP URL（不经 L1/L2） | — | — |
| 追踪 | `X-Trace-Id` 透传；写 `layer=L3` 事件 | 写 `layer=L1` 事件 | 写 `layer=L2` 事件 |

**为什么 L3 不直接调 L0 或云端模型**：分层契约规定"L2–L5 只认 L1 网关"，
这样 Key 签发、限流、用量统计集中在 L1，L3 无需知道后端是 L0 还是云端。

**为什么 `tool` 步骤不走 Agent**：工具调用是工作流编排的确定性动作（如"创建订单"），
需要幂等键与重试语义；若交给 L2 的 ReAct 循环，决策不确定且难以保证"只执行一次"。

---

## 4. 可测试性设计

- **依赖显式注入**：`WorkflowService(settings, store=, trace_writer=, tools=)`、
  `WorkflowExecutor(store, trace_writer, settings, idempotency_manager, tools)`；
  无模块级单例，测试可注入 PostgreSQL 测试 schema（`l3_test`）与临时 Trace 目录。
- **HTTP 全可 stub**：`httpx.AsyncClient` 可注入 `StepContext.http_client`，
  L1/L2 调用在单测中全部用 `httpx.MockTransport` 拦截，零真实网络请求。
- **可注入工具**：`WorkflowService(tools={"flaky": ...})` 注入失败/计数工具，
  用于重试与恢复测试（生产零侵入）。
- **生产代码零测试分支**：测试所需的可调项（退避秒数、max_steps、tools）全部走
  配置或构造参数，不写 `if test_mode`。

---

## 5. 单进程 vs 分布式（已知取舍）

MVP 明确不做多 worker 调度（`BOUNDARY.md`）。当前实现的隐含前提：

1. 一次 run 只被一个执行上下文推进（无 run 级租约锁）；
2. 调度轮询（`CronScheduler.tick`）在单进程内串行触发；
3. PostgreSQL 支持并发连接，但仍无行锁/租约保护同一 run（见 §5 的 `SELECT ... FOR UPDATE` 演进方向）。

若要多副本：在 `resume`/`submit_approval` 前对 `workflow_runs` 行加
`SELECT ... FOR UPDATE` 或引入 `lease_owner/lease_expires_at` 列即可；
`checkpoint` 的事务语义已就绪，不需要改模型。

---

## 6. 演进路线（不改变当前契约的增量）

| 方向 | 落点 | 影响面 |
|---|---|---|
| 确定性回放 | `step_runs` 加 `input_digest`，重放时校验输入一致性 | 仅新增列 |
| 审批超时 | `ApprovalRequest.expires_at` + 定时扫描 | 新增字段与一个 tick |
| 子工作流嵌套 | 新增 `subworkflow` 步骤类型 | 新执行器，engine 支持递归调用 |
| 多租户 | `workflow_runs/step_runs` 加 `tenant_id`，API 按头过滤 | DB 列 + 查询过滤 |
| SQL 迁移 | 引入 alembic 迁移脚本 | 替换 `CREATE IF NOT EXISTS` |
