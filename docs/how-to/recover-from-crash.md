# 如何在节点崩溃后恢复工作流执行（Resume）

> 目标：进程被 kill / 异常中断后，从最后完成的步骤继续，已完成步骤不重跑。

---

## 1. 恢复的三种入口

```bash
# CLI
wf resume <run_id>

# REST API
curl -X POST http://127.0.0.1:8300/v1/runs/<run_id>/resume
```

```python
# 代码内
service = WorkflowService(settings)
await service.initialize()
run = await service.resume(run_id)
```

三者行为一致：读库分析 → 回填上下文 → 跳过终态步骤 → 从断点继续。

---

## 2. 恢复决策表

库中现场由 `step_runs` 与 `workflow_runs` 决定恢复动作：

| 现场 | 恢复动作 |
|---|---|
| 步骤为 `COMPLETED` / `SKIPPED` / `REJECTED` | **跳过**（沿其 `next_step` 继续） |
| 步骤为 `RUNNING`（崩溃时的孤儿） | 重新评估：幂等键 `COMPLETED` 则复用缓存，否则重跑 |
| 步骤为 `WAITING_APPROVAL` 且审批待决 | 保持 `SUSPENDED` 返回（不重复创建审批） |
| `workflow_runs.status = FAILED` | 重跑失败步骤（人工介入后的重试） |
| `workflow_runs.status = RUNNING` | 视为假死现场，从 `current_step` 继续 |
| `workflow_runs.status = COMPLETED` | 幂等返回，不执行任何步骤 |
| `workflow_runs.status = CANCELLED` | 拒绝恢复（409） |

---

## 3. 手工复现一次崩溃恢复（本地验证）

```bash
# 1. 跑一个 3 步工作流（第 2 步会阻塞，便于 kill）
.venv/bin/python -m tests.helpers._crash_worker traces data/counters.log &
# 2. 等 counters.log 出现 start:s2 后强杀
pkill -9 -f tests.helpers._crash_worker

# 3. 查看现场（status=RUNNING, current_step=s2）
.venv/bin/python -m workflow_engine export <run_id>

# 4. 恢复
.venv/bin/python -m workflow_engine resume <run_id>
# → status: COMPLETED；counters.log 中不会出现第二次 start:s1
```

自动化版本见 `tests/test_durable_recovery.py::test_real_process_kill_resume_from_checkpoint`
与 `tests/test_e2e_integration.py::test_boundary_1_durable_persistence_after_kill`。

---

## 4. 批量检测未完成运行（运维用法）

```python
from workflow_engine.engine.recovery import RecoveryManager

manager = RecoveryManager(service.store)
for run in await manager.detect_incomplete_runs():
    print(run.run_id, run.status, run.current_step)
    # 逐个调用 await service.resume(run.run_id)
```

`detect_incomplete_runs()` 返回 `RUNNING` / `SUSPENDED` / `PENDING` 三种状态的运行。

---

## 5. 注意事项

1. **恢复不会绕过审批**：`SUSPENDED` 且待决审批的运行，`resume` 仍返回 `SUSPENDED`。
2. **副作用需幂等保护**：孤儿步骤会被重新执行；若该步骤有外部副作用，
   必须设置 `idempotency_key` 或 `params.idempotent`（默认已开启），
   否则可能重复调用。见 [`configure-idempotent-tool.md`](configure-idempotent-tool.md)。
3. **恢复读取当前定义**：`workflow_runs` 不保存 DSL 快照（V2 已删 `spec_json`），恢复时按 `workflow_id`
   读取当前工作流定义；运行中更新定义前请确认步骤仍兼容（需快照语义时见 `explanation/persistence.md` §2）。
4. **不要写入超过一次运行的并发恢复**：MVP 单进程无租约锁，
   同一 `run_id` 并行 `resume` 会产生竞争（生产需加锁）。
