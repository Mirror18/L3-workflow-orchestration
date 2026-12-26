# L3 工作流编排引擎 · 项目验收报告

- **报告日期**：2026-12-27
- **版本**：0.1.0（最小 MVP）
- **测试命令**：`.venv/bin/python -m pytest -q`
- **测试结果**：**217 passed, 1 skipped**（跳过项为需显式配置 `AICODING_TEST_POSTGRES_URL` 的真实 PostgreSQL 集成测试）
- **代码规模**：`workflow_engine/` 5,896 行（含注释/docstring）；`tests/` 3,882 行
- **提交历史**：P0 → P1 → P2 → P3 → P4 → P5 → P6 每阶段独立 commit

---

## 1. 交付物清单

### 1.1 代码模块（按 `ARCHITECTURE.md` 拓扑）

| 层 | 文件 | 说明 |
|---|---|---|
| 入口 | `cli.py`、`__main__.py` | `wf` 命令：check/run/serve/resume/approve/export |
| 协议层 | `api/app.py`、`api/{workflows,runs,approvals,schedules,errors}.py` | FastAPI :8300 全量契约端点 |
| 服务门面 | `engine/service.py` | 注册/启动/审批/恢复/取消/详情/导出 |
| 执行 | `engine/executor.py`、`engine/state_machine.py`、`engine/recovery.py` | 步进调度、状态机守卫、断点恢复 |
| 解析 | `parser/{yaml_parser,expression,template}.py` | DSL 解析校验 + 受限 AST + 模板渲染 |
| 步骤 | `steps/{base,llm,agent,tool,approval,condition,parallel}_step.py` | 六类可插拔执行器 |
| 支撑 | `idempotency/manager.py`、`scheduler/cron.py`、`trace.py`、`config.py` | 幂等、cron、Trace、配置 |
| 存储 | `store/{base,sqlite,postgres}.py`、`store/__init__.py` | 双驱动持久化 + 工厂 |
| 模型 | `models/{workflow,execution,approval,schedule,idempotency,common}.py` | 纯数据模型 |

### 1.2 设计文档（`docs/`，Diátaxis 四象限）

- **Explanation**：`state-machine.md`、`persistence.md`、`idempotency.md`、`architecture-decisions.md`
- **Reference**：`workflow-spec.md`、`api.md`、`cli.md`、`config.md`、`config.example.toml`
- **Tutorials**：`getting-started.md`
- **How-to**：`define-hitl-workflow.md`、`recover-from-crash.md`、`configure-idempotent-tool.md`、
  `write-conditional-branch.md`、`setup-cron-schedules.md`
- **阶段报告**：`phase-reports/P1..P6`
- **本报告**：`project_report.md`

### 1.3 示例工作流（`examples/workflows/`）

- `simple_llm_tool.yaml`：LLM 调用 + 工具调用（需 L1 或 Mock）
- `hitl_approval.yaml`：人工审批 + 拒绝分支（可离线运行）
- `parallel_research.yaml`：三分支并行调研 + 汇总（可离线运行）
- `durable_retry.yaml`：重试策略示例（可离线运行）

---

## 2. `BOUNDARY.md` 验收标准逐项核对

### 2.1 验收标准对照表

| # | 验收标准（`BOUNDARY.md`） | 状态 | 证据测试 | 实现落点 |
|---|---|---|---|---|
| 1 | **持久化**：执行到第 N 步时 kill 进程，重启后从第 N 步继续，已完成步骤不重跑 | ✅ | `test_e2e_integration.py::test_boundary_1_durable_persistence_after_kill`；`test_durable_recovery.py::test_real_process_kill_resume_from_checkpoint` | `store/*` + `engine/executor.py` + `engine/recovery.py` |
| 2 | **幂等**：工具调用步骤在恢复/重试时不重复产生副作用（幂等键验证） | ✅ | `test_e2e_integration.py::test_boundary_2_idempotent_tool_calls`；`test_idempotency.py` 6 项 | `idempotency/manager.py` + `steps/tool_step.py` |
| 3 | **重试**：注入失败的步骤按配置重试，超限后标记失败且可人工重跑 | ✅ | `test_e2e_integration.py::test_boundary_3_retry_then_manual_rerun`；`test_retry.py` 7 项 | `engine/executor.py::_execute_step_with_retry` + `models/workflow.py::RetryPolicy` |
| 4 | **审批**：审批步骤暂停，approve 后继续执行，reject 后走拒绝分支 | ✅ | `test_e2e_integration.py::test_boundary_4_approval_approve_and_reject`；`test_approval.py` 7 项 | `steps/approval_step.py` + `engine/service.py::submit_approval` |
| 5 | **定时**：cron 触发的工作流按计划执行 | ✅ | `test_e2e_integration.py::test_boundary_5_cron_schedule_triggers`；`test_scheduler.py` 12 项 | `scheduler/cron.py` |
| 6 | **记录**：运行详情 API 返回完整步骤状态与输出 | ✅ | `test_e2e_integration.py::test_boundary_6_run_detail_and_export_api`；`test_api.py` 16 项 | `api/runs.py` + `engine/service.py::run_detail/export_run` |
| 7 | **层间契约**：端口 8300、`GET /healthz`、`POST /v1/workflows`、
`POST /v1/workflows/{id}/runs`、`GET /v1/runs/{run_id}`、
`POST /v1/runs/{run_id}/approvals/{step_id}`、`POST /v1/schedules`、
`GET /v1/runs/{run_id}/export`、CLI `wf run`、Trace 写入 `$AICODING_TRACE_DIR` | ✅ | `test_e2e_integration.py::test_serve_contract_ports_and_healthz_via_subprocess` / `test_examples_parse_and_run`；`test_api.py`；`test_cli.py` 13 项；`test_trace.py` 6 项 | `api/*` + `cli.py` + `trace.py` |

### 2.2 最小 MVP 七项功能覆盖

| MVP 功能 | 实现 | 测试 |
|---|---|---|
| 1. 工作流定义（YAML/JSON，六类步骤） | `parser/yaml_parser.py` + `models/workflow.py` | `test_parser.py` 19 项 |
| 2. Durable 执行（每步持久化） | `store/*` + `executor.py` checkpoint | `test_store.py` 13 项、`test_durable_recovery.py` |
| 3. 断点续跑与幂等 | `recovery.py` + `idempotency/manager.py` | 验收 1、2 |
| 4. 失败重试（次数+退避） | `RetryPolicy` + executor 重试循环 | `test_retry.py` |
| 5. 人工审批（HITL） | `approval_step.py` + `submit_approval` | `test_approval.py` |
| 6. 定时触发（cron） | `scheduler/cron.py` | `test_scheduler.py` |
| 7. 执行记录可查可导出 | `run_detail` / `export_run` + API | `test_api.py` |

---

## 3. 测试统计

| 测试文件 | 数量 | 覆盖重点 |
|---|---|---|
| `test_config.py` | 9 | 默认值、env 覆盖、TOML、非法配置拒绝 |
| `test_trace.py` | 6 | 15 字段完整性、trace_id 归一化与过滤、approval 事件 |
| `test_store.py` | 13 (+1 skipped) | CRUD、Checkpoint 原子性、并发更新、幂等键、审批 CAS；PG 条件测试 |
| `test_parser.py` | 19 | 合法解析、行号错误、10 组非法结构、循环依赖、分支校验 |
| `test_expression.py` | 17 | 比较/逻辑/函数/三元；10 种注入被拦截 |
| `test_idempotency.py` | 6 | 键规则、缓存命中、PENDING 冲突、FAILED 重抢占、跨实例复用 |
| `test_steps.py` | 13 | MockTransport 下 LLM/Agent/Tool/Condition 步骤与 trace 写入 |
| `test_state_machine.py` | 44 | 工作流与步骤转换矩阵全覆盖（合法/非法） |
| `test_executor.py` | 6 | 3 步串行、条件分支、注册/更新、Trace 事件 |
| `test_approval.py` | 7 | 挂起、approve、reject 分支、无 target 失败、错误码、Trace |
| `test_retry.py` | 7 | 退避计算、重试成功/超限、不可重试、人工重跑、超时 |
| `test_durable_recovery.py` | 8 | 崩溃续跑、孤儿步骤、缓存复用、真实 SIGKILL 恢复 |
| `test_parallel.py` | 7 | 并发度验证、结果汇聚、分支失败、分支落库 |
| `test_api.py` | 16 | 全部端点状态码、错误结构、X-Trace-Id、export |
| `test_cli.py` | 13 | 六命令、退出码、真实 `wf serve` 启动 |
| `test_scheduler.py` | 12 | cron 校验/下次时间/到期判定/fire/tick/后台循环 |
| `test_e2e_integration.py` | 9 | `BOUNDARY.md` 6 项验收 + 衔接冒烟（Mock L1、真实起服） |
| **合计** | **217 passed, 1 skipped** | 全量 218 用例收集 |

> 跳过项：`test_store.py::test_postgres_store_roundtrip` 需 `AICODING_TEST_POSTGRES_URL`。

---

## 4. 关键验证现场记录

### 4.1 真实 `SIGKILL` 断点恢复
- worker 子进程执行 3 步工作流，第 2 步阻塞 2s；测试检测 `start:s2` 后发送 `SIGKILL`。
- 重启新 Service 读取同一 SQLite：`status=RUNNING`、`current_step=s2`。
- `resume` 后：`s1` 执行计数 **0**（未重跑）、`s2`=1、`s3`=1，运行 `COMPLETED`。

### 4.2 幂等副作用隔离
- 同一 `idempotency_key`（`{{ inputs.order_id }}`）连续两次执行工具步骤：
  工具调用计数 **保持 1**，第二次返回 `idempotency_hit: true` 且复用 `charge_id=ch_1`。
- 新建 `IdempotencyManager` 实例（模拟进程重启）仍命中缓存。

### 4.3 重试与人工重跑
- `max_retries: 2` + 持续失败工具 → 尝试 3 次后 `FAILED`（`attempt=2`）。
- 修复下游后 `resume` → `COMPLETED`，累计调用 4 次。

### 4.4 审批双分支
- `hitl_approval.yaml` 示例：`SUSPENDED`（`current_step=review_gate`，待决审批 1 条）。
- `approve` → `COMPLETED` 且 `deploy` 执行、`rollback` 未出现。
- `reject` → `COMPLETED` 且步骤 `REJECTED`、`rollback` 执行、`deploy` 未出现。

### 4.5 Cron 触发
- `0 8 * * *` 在 07:00 UTC 不触发；08:01 UTC 触发一次并产生 `COMPLETED` 运行，
  `next_run_at` 推进到次日 `08:00:00Z`。

### 4.6 层间契约与真实起服
- `python -m workflow_engine serve --port <随机>` → `GET /healthz` 200 `{"status":"ok"}`；
  `POST /v1/workflows` 200 注册成功（测试后 `terminate` 收尾）。

---

## 5. 架构约束核查

| 约束 | 核查方式 | 结果 |
|---|---|---|
| `steps/` 不 import `engine/` | `grep -rn "workflow_engine.engine" workflow_engine/steps/` | ✅ 仅注释提及约束 |
| `models/` 纯数据无业务依赖 | 人工核查 import | ✅ 仅 pydantic + 标准库 |
| `api/` 不直接操作 Store / 发外部 HTTP | 路由只调 `app.state.service.*` | ✅ |
| 无模块级单例 | Store/Trace/Service 全部构造注入 | ✅ |
| 外部依赖白名单 | `pyproject.toml` / `requirements.txt` | ✅ fastapi、uvicorn、httpx、pydantic、pyyaml、croniter、aiosqlite、asyncpg、pytest |
| 禁止重型框架 | 依赖清单核查 | ✅ 无 LangChain/Temporal/Airflow 等 |
| 统一错误结构 | `api/errors.py` + API 测试 | ✅ `{"error":{message,type,code}}` |

---

## 6. 已知限制（对齐 `BOUNDARY.md` "不在 MVP 内"）

1. 无可视化编排界面（YAML + CLI/API 即可）。
2. 单进程 worker，无分布式租约锁；多副本需加 run 级锁。
3. 不做确定性回放（恢复只做状态推断）。
4. 并行仅支持一步（分支内为线性步骤序列），无嵌套子工作流。
5. 审批无超时策略（字段 `expires_at` 已预留但未启用）。
6. 无 DB 迁移框架（`CREATE TABLE IF NOT EXISTS`）。
7. 幂等键过期清理未实现（`expires_at` 预留）。

---

## 7. 结论

`BOUNDARY.md` 的 **7 项验收标准全部满足**，最小 MVP 的 **7 项功能全部落地**，
`ARCHITECTURE.md` 的单向依赖与可验证原则全部遵守，全量测试 **217 passed / 1 skipped**，
`git status` 干净。可移交 L4 应用层接入（:8300 / `AICODING_WORKFLOW_URL`）与 L5 评测。
