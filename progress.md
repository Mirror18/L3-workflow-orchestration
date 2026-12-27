# L3 工作流编排 · 任务进度追踪 (Progress)

> 详细任务与验收标准见 `task_plan.md`。本文件用于跟踪阶段状态与当前进度。

---

## 阶段状态看板

| 阶段 | 描述 | 状态 | 启动日期 | 完成日期 |
|---|---|:---:|:---:|:---:|
| **P0** | 架构制定与工程初始化 | ✅ 已完成 | 2026-12-27 | 2026-12-27 |
| **P1** | 基础设施与存储持久化层 | ✅ 已完成 | 2026-12-27 | 2026-12-27 |
| **P2** | 工作流 DSL 解析与步骤体系 | ✅ 已完成 | 2026-12-27 | 2026-12-27 |
| **P3** | 核心状态机驱动与人工审批 (HITL) | ✅ 已完成 | 2026-12-27 | 2026-12-27 |
| **P4** | Durable 断点恢复与并发步骤 | ✅ 已完成 | 2026-12-27 | 2026-12-27 |
| **P5** | Cron 调度器、REST API 与 CLI | ✅ 已完成 | 2026-12-27 | 2026-12-27 |
| **P6** | 综合验收、设计文档与串联打通 | ✅ 已完成 | 2026-12-27 | 2026-12-27 |

---

## 当前活跃上下文

- **当前阶段**：P6 完成，MVP 全部阶段（P0–P6）交付完毕
- **已完成项**：
  - [x] 完成 `ARCHITECTURE.md`（代码架构规范、模块划分、单向依赖拓扑、核心设计机制）
  - [x] 完成 `CONVENTIONS.md`（开发规范、测试要求、提交准则与各阶段 DoD）
  - [x] 完成 `docs/README.md`（Diátaxis 四象限知识库架构索引）
  - [x] 完成 `task_plan.md`（P0-P6 完整实施计划与验收标准）
  - [x] 完成 `findings.md`（环境与技术事实探测记录）
  - [x] 完成 `progress.md`（进度跟踪看板）
  - [x] 完成 `pyproject.toml`、`requirements.txt`、`pytest.ini` 工程配置
- **P1 新增交付**：
  - [x] `workflow_engine/config.py`（env + TOML + Pydantic 校验）
  - [x] `workflow_engine/models/`（workflow / execution / approval / schedule / idempotency / common）
  - [x] `workflow_engine/trace.py`（JSONL 契约事件写入）
  - [x] `workflow_engine/store/`（base 抽象 + SQLite + PostgreSQL + 工厂）
  - [x] `tests/`：test_config / test_trace / test_store（28 passed, 1 skipped）
  - [x] 阶段报告 `docs/phase-reports/P1-基础设施与存储.md`
- **P2 新增交付**：
  - [x] `parser/`：expression（受限 AST）、template（模板变量）、yaml_parser（解析/校验/循环检测）
  - [x] `idempotency/manager.py`：键生成、PENDING/COMPLETED/FAILED、结果缓存
  - [x] `steps/`：base + llm/agent/tool/condition 执行器与注册表
  - [x] 测试 test_parser/test_expression/test_idempotency/test_steps（94 passed, 1 skipped）
  - [x] 阶段报告 `docs/phase-reports/P2-DSL解析与步骤体系.md`
- **P3 新增交付**：
  - [x] `engine/state_machine.py`：工作流/步骤状态转换矩阵与守卫
  - [x] `steps/approval_step.py`：审批挂起与决策消费
  - [x] `engine/executor.py`：串行推进、原子 Checkpoint、重试退避、审批挂起
  - [x] `engine/service.py`：注册/启动/审批/恢复/取消/详情/导出
  - [x] 测试 test_state_machine/test_executor/test_approval/test_retry（152 passed）
  - [x] 阶段报告 `docs/phase-reports/P3-状态机与人工审批.md`
- **P4 新增交付**：
  - [x] `engine/recovery.py`：未完成运行检测、上下文回填、终态跳过、孤儿步骤处置
  - [x] `steps/parallel_step.py`：asyncio.gather 并发分支 + 结果汇聚 + 异常聚合
  - [x] `engine/executor.py`：branch_runner 注入、`WAITING_APPROVAL` 幂等挂起修复
  - [x] 测试 test_durable_recovery（含真实 kill -9 进程恢复）/ test_parallel（167 passed）
  - [x] 阶段报告 `docs/phase-reports/P4-断点恢复与并行.md`
- **P5 新增交付**：
  - [x] `scheduler/cron.py`：croniter 校验/下次触发计算/tick/fire/start/stop
  - [x] `api/`：app 工厂 + workflows/runs/approvals/schedules 路由 + 统一错误结构
  - [x] `cli.py` + `__main__.py`：check/run/serve/resume/approve/export
  - [x] 测试 test_api(16) / test_cli(13, 含真实起服) / test_scheduler(12)
  - [x] 阶段报告 `docs/phase-reports/P5-API与CLI.md`
- **P6 新增交付**：
  - [x] 设计文档：state-machine / persistence / idempotency / architecture-decisions
  - [x] 参考文档：workflow-spec / api / cli / config / config.example.toml
  - [x] 教程与操作指南：getting-started + 5 篇 how-to（各象限含 README 索引）
  - [x] 示例工作流 4 个：simple_llm_tool / hitl_approval / parallel_research / durable_retry
  - [x] `tests/test_e2e_integration.py`：BOUNDARY.md 7 项验收 + 串联冒烟（9 项）
  - [x] `docs/project_report.md` 验收证据报告
  - [x] 更新 README.md / findings.md / 各象限索引
- **下一步**：移交 L4（:8300 接入）与 L5（评测目标）；后续迭代见
  `docs/explanation/architecture-decisions.md` §6 演进路线。

- 联调修复：agent 步骤 URL 改为 `/v1/runs`；`normalize_trace_id` 保留上游 `tr_*`；`default_model` 默认改 `qwen3-0.6b`；文档/单测同步（217 passed, 1 skipped）。

- 架构重构：新增 `POST /v1/runs/{run_id}/cancel`、`start_run` 支持 `X-Parent-Span-Id`/`parent_span_id` 工作流根 span、step/callback 下游透传父 span；供 L4 委托任务编排与审批；补测试（218 passed, 1 skipped）。
