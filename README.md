# L3 工作流编排引擎 (Workflow Orchestration)

> 定位：让 Agent 任务**可持久化、可恢复、可审批**的工作流引擎（Durable Workflow Engine）。
> 最小 MVP 边界见 `BOUNDARY.md`；代码与模块架构约定见 `ARCHITECTURE.md`；开发与测试规范见 `CONVENTIONS.md`；
> 验收结果见 [`docs/project_report.md`](docs/project_report.md)。

**状态**：MVP 完成 · 测试 `217 passed, 1 skipped` · 6 次阶段 Commit（P1–P6）

---

## 1. 核心特性

- **工作流 DSL 定义**：YAML/JSON 描述任务步骤，内建六类步骤：
  - `llm`：调用 L1 模型网关（OpenAI 兼容 `/v1/chat/completions`）
  - `agent`：调用 L2 Agent 运行时（`/v1/runs`）
  - `tool`：本地/HTTP 工具调用（默认带幂等保护）
  - `approval`：人工审批挂起（HITL，支持 reject 分支）
  - `condition`：受限 AST 表达式条件分支（禁止 `eval`）
  - `parallel`：多分支 `asyncio.gather` 并发与结果汇聚
- **Durable 状态机执行**：Step-level 原子 Checkpoint 落库；进程被 `kill -9` 后重启可继续
  （Resume），已完成步骤绝不重复执行（真实 `SIGKILL` 测试验证）。
- **幂等性保障**：`idem_<run_id>_<step_id>_<参数摘要>` 或业务唯一键模板；命中缓存直接复用结果，
  不产生二次副作用。
- **失败重试策略**：步骤级 `max_retries` / `fixed|exponential` 退避 / 超时；超限后 `FAILED`
  并可人工 `resume` 重跑。
- **人工审批协同 (HITL)**：遇审批步骤自动 `SUSPENDED` 释放执行循环；
  经 REST API / CLI 注入 `approve` / `reject` 后自动唤醒并驱动分支。
- **定时调度**：`croniter` 驱动，支持注册/激活/暂停/手动触发。
- **全链路追踪**：`workflow_run` / `workflow_step` / `approval` 事件追加写入
  `$AICODING_TRACE_DIR/trace.jsonl`（15 字段契约），`X-Trace-Id` 贯穿。

---

## 2. 架构

```
wf CLI / FastAPI :8300
        │
        ▼
api/  ──────────▶ engine/service.py（WorkflowService 门面）
                        │
        ┌───────────────┼───────────────┬────────────────┬──────────────┐
        ▼               ▼               ▼                ▼              ▼
 engine/executor.py  engine/         engine/         parser/        steps/
 （步进+重试+审批）   state_machine   recovery        （DSL/表达式/  （llm/agent/tool/
        │               .py             .py            模板）         approval/condition/
        │                                                           parallel）
        ▼
 store/（SQLite + PostgreSQL 双驱动） · trace.py · idempotency/ · scheduler/cron.py
```

单向依赖：`cli → api → engine/service → {engine, parser, steps, store, trace, idempotency, scheduler} → models`；
`steps/` 不 import `engine/`，`models/` 零业务依赖（详见 `ARCHITECTURE.md`）。

---

## 3. 快速上手

```bash
# 1. 安装依赖
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# 2. 环境检查（配置 / 存储 / Trace / L1·L2 可达性）
.venv/bin/python -m workflow_engine check

# 3. 离线运行示例工作流
.venv/bin/python -m workflow_engine run examples/workflows/durable_retry.yaml
.venv/bin/python -m workflow_engine run examples/workflows/parallel_research.yaml \
  --input '{"topic":"Durable"}'

# 4. 体验人工审批
.venv/bin/python -m workflow_engine run examples/workflows/hitl_approval.yaml \
  --input '{"version":"v1","change":"新增功能"}' --json
.venv/bin/python -m workflow_engine approve <run_id> review_gate --decision reject

# 5. 启动 HTTP 服务（默认 127.0.0.1:8300）
.venv/bin/python -m workflow_engine serve
curl http://127.0.0.1:8300/healthz

# 6. 运行测试
.venv/bin/python -m pytest -q
```

**配置**：环境变量 或 TOML（`AICODING_CONFIG`）。完整清单见
[`docs/reference/config.md`](docs/reference/config.md) 与
[`docs/config.example.toml`](docs/config.example.toml)。

```bash
export AICODING_L3_DATABASE_URL=postgresql://aicoding:aicoding@127.0.0.1:55432/aicoding
export AICODING_L3_DB_SCHEMA=l3
export AICODING_RABBITMQ_URL=amqp://aicoding:aicoding@127.0.0.1:5672/   # 可选：启用事件/定时队列
export AICODING_GATEWAY_URL=http://127.0.0.1:8100/v1
export AICODING_GATEWAY_KEY=<key>
export AICODING_AGENT_URL=http://127.0.0.1:8200
export AICODING_TRACE_DIR=./traces
```

---

## 4. 知识库导航 (Diátaxis)

完整技术文档位于 `docs/`（索引见 [`docs/README.md`](docs/README.md)）：

- **教程** [`docs/tutorials/`](docs/tutorials/README.md) — [5 分钟跑通第一个 Durable 工作流](docs/tutorials/getting-started.md)
- **实操指南** [`docs/how-to/`](docs/how-to/README.md) — 审批 / 幂等工具 / 条件分支 / Cron / 崩溃恢复
- **技术参考** [`docs/reference/`](docs/reference/README.md) — [DSL 规范](docs/reference/workflow-spec.md)、
  [API 契约](docs/reference/api.md)、[CLI 手册](docs/reference/cli.md)、[配置参考](docs/reference/config.md)
- **原理解释** [`docs/explanation/`](docs/explanation/README.md) — [状态机](docs/explanation/state-machine.md)、
  [持久化](docs/explanation/persistence.md)、[幂等](docs/explanation/idempotency.md)、
  [架构决策](docs/explanation/architecture-decisions.md)
- **验收报告** [`docs/project_report.md`](docs/project_report.md) · **阶段报告** [`docs/phase-reports/`](docs/phase-reports/)

---

## 5. 目录结构

```
workflow_engine/
  cli.py  __main__.py          wf 命令入口（check/run/serve/resume/approve/export）
  config.py                     配置（env + TOML + Pydantic 校验）
  trace.py                      JSONL Trace 写入（层间契约）
  api/                          FastAPI（:8300）端点与错误结构
  engine/                       service / executor / state_machine / recovery
  parser/                       yaml_parser / expression / template
  steps/                        base + llm/agent/tool/approval/condition/parallel
  store/                        WorkflowStore 抽象 + PostgreSQL(asyncpg)；migrations/Flyway
  idempotency/                  幂等管理器
  scheduler/                    Cron 调度
  models/                       纯数据模型（workflow/execution/approval/schedule/idempotency）
examples/workflows/             四个示例工作流
tests/                          218 个用例（单元 + 集成 + 真实进程 kill 恢复）
docs/                           Diátaxis 知识库 + 阶段报告 + 验收报告
```

---

## 6. 验收状态

`BOUNDARY.md` 七项验收标准全部满足，逐项证据见 [`docs/project_report.md`](docs/project_report.md)：

| 验收项 | 状态 |
|---|---|
| 持久化（kill 后从第 N 步继续，已完成不重跑） | ✅ |
| 幂等（工具调用不重复副作用） | ✅ |
| 重试（按配置重试，超限失败可人工重跑） | ✅ |
| 审批（暂停 → approve 继续 / reject 分支） | ✅ |
| 定时（cron 按计划执行） | ✅ |
| 记录（详情 API 返回完整步骤状态与输出，可导出） | ✅ |
| 层间契约（端口 8300、全部端点、CLI、Trace 契约） | ✅ |
