# 原理解释 · 索引

解释「为什么这样设计」与深层机制。四篇主文档覆盖 `BOUNDARY.md` 要求的核心设计说明：

- [工作流与步骤状态机设计原理](state-machine.md)
  - 强约束状态机的动机、工作流 6 状态与步骤 7 状态转换矩阵
  - 执行循环与 Checkpoint 对齐、崩溃恢复的状态推断
  - 审批挂起/唤醒、重试与状态机的交互
- [Durable 持久化与 Checkpoint 机制](persistence.md)
  - 6 张表的模型与设计取舍（为何 run 自带 DSL 快照、为何 attempt 聚合一行）
  - PostgreSQL + SQLite 双驱动的理由与差异处理
  - Checkpoint 原子性、崩溃现场推断、与 Trace 的分工
- [幂等性设计与副作用防护模型](idempotency.md)
  - 幂等键生成规则（`run_id` + `step_id` + 参数摘要）
  - PENDING/COMPLETED/FAILED 生命周期与 `execute_once`
  - 与重试/恢复的交互时序、对 `ARCHITECTURE.md` §3.3 的修正
- [系统架构与层间协作考量](architecture-decisions.md)
  - 为什么自研极简引擎而非 Temporal/Airflow/LangChain
  - L3 与 L1/L2 的边界切分、单向依赖与可测试性

---

## 相关

- 阶段实施记录（目标/实施/问题/验收）：[`../phase-reports/`](../phase-reports/)
- 综合验收报告：[`../project_report.md`](../project_report.md)
- 技术契约：[`../reference/`](../reference/)
- [测试设计与目录架构](testing-architecture.md)：测试分层、l3_test 隔离、真实 SIGKILL 恢复测试与扩展规范
