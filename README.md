# L3 工作流编排引擎 (Workflow Orchestration)

> 定位：让 Agent 任务**可持久化、可恢复、可审批**的工作流引擎（Durable Workflow Engine）。
> 最小 MVP 边界见 `BOUNDARY.md`；代码与模块架构约定见 `ARCHITECTURE.md`；开发与测试规范见 `CONVENTIONS.md`。

---

## 1. 核心特性

- **工作流 DSL 定义**：支持 YAML/JSON 描述任务步骤，内建步骤类型：
  - `llm`：调用 L1 模型网关（OpenAI 兼容 `/v1/chat/completions`）
  - `agent`：调用 L2 Agent 运行时（`/v1/runs`）
  - `tool`：本地/HTTP 工具调用（带幂等保护）
  - `approval`：人工审批挂起（HITL）
  - `condition`：安全 AST 表达式条件分支与动态跳转
  - `parallel`：多任务轻量级并发执行与汇总
- **Durable 状态机执行**：Step-level 原子级 Checkpoint 事务落库，进程被 kill 重启后无损恢复续跑（Resume），已完成步骤绝不重复执行。
- **幂等性保障**：内置幂等键生成与副作用拦截管理，避免重试或恢复时重复执行外部非幂等操作。
- **失败重试策略**：步骤级配置重试次数、退避间隔与超时控制，支持超限后人工重跑。
- **人工审批协同 (HITL)**：工作流遇到审批步骤自动暂停释放资源，通过 REST API / CLI 注入 `approve` / `reject` 驱动分支决策。
- **定时调度**：基于 Cron 表达式自动定时触发工作流执行。
- **全链路追踪**：事件（`workflow_run` / `workflow_step` / `approval`）追加写入 `$AICODING_TRACE_DIR/trace.jsonl`，贯穿 `X-Trace-Id`。

---

## 2. 知识库导航 (Diátaxis)

本项目完整技术文档位于 `docs/` 目录，按照 Diátaxis 四象限体系组织（索引见 [`docs/README.md`](docs/README.md)）：

- **教程 (Tutorials)**：[`docs/tutorials/`](docs/tutorials/README.md) — 从零构建并运行第一个 Durable 工作流
- **实操指南 (How-to)**：[`docs/how-to/`](docs/how-to/README.md) — 审批配置、幂等工具接入、断点续跑实操
- **技术参考 (Reference)**：[`docs/reference/`](docs/reference/README.md) — [DSL 语法规范](docs/reference/workflow-spec.md)、[API 接口契约](docs/reference/api.md)、[CLI 手册](docs/reference/cli.md)
- **原理解释 (Explanation)**：[`docs/explanation/`](docs/explanation/README.md) — [状态机设计](docs/explanation/state-machine.md)、[Durable 持久化](docs/explanation/persistence.md)、[幂等防护模型](docs/explanation/idempotency.md)

---

## 3. 快速上手

```bash
# 1. 检查环境与依赖
python -m workflow_engine.cli check

# 2. 启动服务（默认端口 8300）
python -m workflow_engine.cli serve --host 127.0.0.1 --port 8300

# 3. 本地执行示例工作流
wf run examples/workflows/simple_llm_tool.yaml
```
