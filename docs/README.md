# L3 工作流编排 · 知识库索引 (Diátaxis)

> 本目录是 L3 工作流编排引擎（`L3-workflow-orchestration`）的知识库总入口。
> 采用 **Diátaxis 四象限** 架构组织，按读者意图将文档清晰分层。

---

## 知识库四象限全景

```
                          学习导向 (Learning)
                                 │
              Tutorials (教程)   │   Explanation (原理解释)
            ─────────────────────┼─────────────────────
              How-to (实操指南)  │   Reference (参考规范)
                                 │
                          工作导向 (Working)
```

---

## 1. 教程 (Tutorials) — 从零上手

适合刚接触本项目的新手，按部就班完成端到端操作：

- [教程索引](tutorials/README.md)
- [快速入门：运行第一个 Durable 工作流](tutorials/getting-started.md)
  - 环境准备（虚拟环境、依赖安装、数据库初始化）
  - 编写并运行一个包含 LLM 调用与工具调用的简单工作流
  - 使用 CLI 和 API 查看运行结果

---

## 2. 实操指南 (How-to Guides) — 解决具体问题

面向完成特定业务场景任务的开发者（索引见 [how-to/README.md](how-to/README.md)）：

- [如何定义一个包含人工审批（HITL）的工作流](how-to/define-hitl-workflow.md)
- [如何配置带幂等保护的第三方工具调用](how-to/configure-idempotent-tool.md)
- [如何编写多条件分支与动态跳转逻辑](how-to/write-conditional-branch.md)
- [如何配置 Cron 定时调度触发工作流](how-to/setup-cron-schedules.md)
- [如何在节点崩溃后恢复工作流执行 (Resume)](how-to/recover-from-crash.md)

---

## 3. 参考规范 (Reference) — 事实清单与技术契约

无解说、高密度的确定性技术事实，随时查阅（索引见 [reference/README.md](reference/README.md)）：

- [工作流 YAML/JSON DSL 规范手册](reference/workflow-spec.md)：步骤属性、输入输出映射、模板变量、重试配置
- [配置项与环境变量参考手册](reference/config.md)：端口、数据库 URL、重试默认值、超时、Trace 目录
- [HTTP REST API 契约与接口列表](reference/api.md)：`/v1/workflows`、`/v1/runs`、`/v1/approvals`、`/healthz`
- [CLI 命令参考手册 (`wf`)](reference/cli.md)：`wf run`、`wf check`、`wf serve`、`wf resume`、`wf approve`
- [配置示例](config.example.toml)：完整的 TOML 配置模版与注释说明
- [数据库设计（13 表 / 迁移 / Checkpoint 语义）](reference/database-schema.md)：PostgreSQL `l3` schema 表结构、索引、枚举与保留策略

---

## 4. 原理解释 (Explanation) — 架构取舍与深层原理

解释「为什么这样设计」，深入技术内部机制（**包含 BOUNDARY.md 要求的核心设计文档**；索引见 [explanation/README.md](explanation/README.md)）：

- [工作流与步骤状态机设计原理](explanation/state-machine.md)
  - 状态流转图解、非法转换拦截
  - 审批挂起与断点对齐机制
- [Durable 持久化与 Checkpoint 机制](explanation/persistence.md)
  - 为什么选择 PostgreSQL + 事务 Checkpoint
  - 崩溃时刻状态推断与恢复重放算法
- [幂等性设计与副作用防护模型](explanation/idempotency.md)
  - 为什么不能裸跑工具
  - 幂等键生成、生命周期与结果缓存
- [系统架构与层间协作考量](explanation/architecture-decisions.md)
  - 为什么自研极简引擎而非集成 Temporal/Airflow
  - L3 与 L1 模型网关、L2 Agent 运行时的边界切分
- [测试设计与测试目录架构](explanation/testing-architecture.md)：测试分层、l3_test 隔离、真实 SIGKILL 恢复测试与扩展规范

---

## 5. 项目过程与验收文档

- [项目验收报告](project_report.md)：`BOUNDARY.md` 七项验收标准逐项核对与测试证据
- 阶段实施报告（每阶段：目标 / 做了什么 / 遇到的问题与解决 / 验收对照）：
  - [P1 基础设施与存储](phase-reports/P1-基础设施与存储.md)
  - [P2 DSL 解析与步骤体系](phase-reports/P2-DSL解析与步骤体系.md)
  - [P3 状态机与人工审批](phase-reports/P3-状态机与人工审批.md)
  - [P4 断点恢复与并行](phase-reports/P4-断点恢复与并行.md)
  - [P5 API 与 CLI](phase-reports/P5-API与CLI.md)
  - [P6 综合验收与文档](phase-reports/P6-综合验收与文档.md)
