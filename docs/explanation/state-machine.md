# 工作流与步骤状态机设计原理

> 对应实现：`workflow_engine/engine/state_machine.py`、`workflow_engine/engine/executor.py`、
> `workflow_engine/engine/recovery.py`。本文解释「为什么这样设计」以及崩溃/审批/重试三种
> 中断形态如何在同一个状态机上自洽。

---

## 1. 为什么要有强约束状态机

工作流引擎的每一步都伴随**副作用**（写数据库、调外部 HTTP、发起审批）。若状态可以随意
改写，就会产生以下不可恢复的故障：

- 已完成步骤被重新执行 → 重复下单/重复扣费；
- 崩溃后把 `RUNNING` 当作 `FAILED` → 丢失可恢复的中间态；
- 审批挂起时误将步骤置为 `COMPLETED` → 绕过人工确认。

因此 L3 采用**显式转换矩阵 + 守卫函数**：任何状态变更都必须先通过
`assert_run_transition` / `assert_step_transition`，非法流转抛
`InvalidStateTransitionError`，在测试里被当作**契约**而非异常。

---

## 2. 工作流状态机（WorkflowRun）

实现见 `RUN_TRANSITIONS`（`frozenset` 声明，便于矩阵级断言）。

```
                    ┌───────────────┐
                    │   PENDING     │
                    └───┬───────┬───┘
                        │       │
                 run    │       │ cancel
                        ▼       ▼
      ┌───────────► ┌───────────┐ ──► ┌───────────┐
      │             │  RUNNING  │     │ CANCELLED │ (终态)
      │             └─┬──┬──┬───┘     └───────────┘
      │               │  │  │
      │      suspend  │  │  │ success
      │               ▼  │  └──────────────────────► ┌───────────┐
      │   ┌──────────────┐│                        │ COMPLETED │ (终态)
      │   │  SUSPENDED   ││                        └───────────┘
      │   └──┬───────┬───┘│
      │      │       │    │ failure
      └─approve       │    ▼
        /resume       │  ┌───────────┐  人工重跑(resume)
                      └─►│  FAILED   │────────────────┐
                         └───────────┘                │
                              ▲                       │
                              └──────────────────────┘
```

关键取舍：

| 转换 | 理由 |
|---|---|
| `PENDING → RUNNING` | 正常启动；`PENDING → COMPLETED` 被禁止，避免"未运行即成功" |
| `RUNNING → SUSPENDED` | 审批挂起；挂起不结束运行，保留 `current_step` 供唤醒定位 |
| `SUSPENDED → RUNNING` | 审批决策提交后唤醒（`submit_approval` 内部走 `resume`） |
| `FAILED → RUNNING` | 人工介入重跑（固定失败后修复下游，`wf resume`） |
| `COMPLETED/CANCELLED` 只允许自反 | 终态不可逆，防止"复活"已完成运行破坏幂等 |

> `SUSPENDED → COMPLETED` **被显式禁止**：挂起状态下必须经过一次决策/恢复，避免"挂起即完成"
> 的静默成功。

---

## 3. 步骤状态机（StepRun）

```
   ┌──────────┐
   │ PENDING  │
   └──┬────┬──┘
      │    └───────────────────────► SKIPPED (条件未命中)
      ▼
  ┌──────────┐  fail   ┌─────────┐
  │ RUNNING  │────────►│ FAILED  │
  └──┬──┬──┬─┘         └────┬────┘
     │  │  │                │ retry / resume
     │  │  │                └──────────► RUNNING
     │  │  └──────┐
     │  │         ▼
     │  │   ┌───────────────────┐   approve   ┌───────────┐
     │  │   │ WAITING_APPROVAL  │────────────►│ COMPLETED │
     │  │   └───────────────────┘   reject    └───────────┘
     │  │                              │
     │  └──────────────────────────────┤
     │                                 ▼
     │                          ┌──────────┐
     └───── success ───────────►│ REJECTED │ (终态)
                                └──────────┘
```

要点：

- **`RUNNING → WAITING_APPROVAL`**：审批步骤独有，表示"外部决策待定"；
  此时不再允许回到 `RUNNING`（必须经决策流转），防止审批被绕开重跑。
- **`FAILED → RUNNING`**：重试与恢复共用同一条边，因此"重试"与"断点续跑"
  在状态机上无需区分——区别只在于是否跳过其它已完成步骤。
- **终态集合 `TERMINAL_STEP_STATUSES = {COMPLETED, REJECTED, SKIPPED}`**：
  恢复流程严格跳过这些状态（见 §5）。

---

## 4. 执行循环与 Checkpoint 对齐

`WorkflowExecutor.execute_run` 的主循环每次迭代：

1. 读取已有 `step_runs`，把终态步骤放入 `completed` 索引；
2. 若 `current_step` 命中 `completed` → 直接取该记录的 `next_step` 继续（**不执行**）；
3. 若命中 `WAITING_APPROVAL` 且审批待决 → 保持 `SUSPENDED` 并 `return`（**不重复发审批**）；
4. 否则：**步骤前** `checkpoint(run, StepRun(status=RUNNING))`；
5. 执行步骤（含超时与重试循环）；
6. **步骤后** `checkpoint(run, StepRun(status=COMPLETED, output_json, next_step))`（落库列 `input_summary`/`output_summary`）
   + 更新 context`。

```
时间线（崩溃点）：
  PENDING ──> [RUNNING 落库] ── 执行 ──> [COMPLETED+context 落库] ──> 下一跳
                    ▲
                    └── kill -9 在这里 → 重启后该步骤为"孤儿"，重新执行
                                          （有幂等键则复用缓存）
```

**为什么必须"前/后两次落库"**：

- 只有前落库：崩溃时该步骤在库中不存在 → 恢复时"看起来没跑过"，但外部可能已有副作用
  → 所以要配幂等键兜底；
- 只有后落库：崩溃时不知道当前在哪一步 → 无法定位恢复起点；
- 两次都落：既可定位（`current_step` + `RUNNING` 记录），又能靠幂等键避免重复副作用。

---

## 5. 崩溃恢复与状态推断

`RecoveryManager.analyze` 的三分类：

| 库中状态 | 恢复动作 | 依据 |
|---|---|---|
| `COMPLETED` / `SKIPPED` / `REJECTED` | 严格跳过（读 `next_step` 继续） | 终态不可变，重跑会破坏副作用幂等 |
| `RUNNING`（孤儿） | 重新评估：有权等键 `COMPLETED` 则复用缓存，否则重跑该步 | 崩溃点恰在此步，未确认完成 |
| `WAITING_APPROVAL` | 保持 `SUSPENDED` 等待决策 | 审批未决不得绕过 |

恢复算法（`_compute_next_step`）：

```
candidate = run.current_step or spec.entry_step_id()
while candidate and candidate != END:
    if candidate not in completed: return candidate
    candidate = completed[candidate].next_step or resolve_next_step(spec, candidate)
return None  # 全部完成 → 运行收尾为 COMPLETED
```

该算法只做**跳转链遍历**，不需要重放历史输入，因此恢复是 O(步骤数) 的纯读操作，
不引入"确定性回放"的复杂度（与 `BOUNDARY.md` 中"回放作为加分项"的取舍一致）。

---

## 6. 审批（HITL）与状态机对齐

审批挂起（`_suspend_for_approval`）：

```
step_run.status = WAITING_APPROVAL
run.status      = SUSPENDED    (assert SUSHENDED 合法性)
run.current_step = step.id
落库: create_approval(request) + checkpoint(run, step_run)
Trace: write_approval(decision=None, status="suspended")
```

审批决策（`WorkflowService.submit_approval`）：

```
校验: run.status == SUSPENDED（否则 409）
校验: 存在待决审批（否则 404）
CAS : resolve_approval(... WHERE decision IS NULL)  ← 防重复提交
approve → step_run=COMPLETED, next = step.next / 顺序下一跳
reject  → step_run=REJECTED, next = reject_target
         无 reject_target → run=FAILED（error 说明原因）
最后 resume(run_id) 唤醒继续
```

**为什么审批挂起不退出进程而只退出执行循环**：挂起是"逻辑态"而非"进程态"，
`SUSPENDED` 可以跨进程/跨天存在；L3 不持有线程或连接等待审批，
审批通过 REST API / CLI 异步注入。

---

## 7. 重试与状态机的交互

`_execute_step_with_retry` 在**同一条 StepRun 记录**上累加 `attempt`：

```
attempt=0 RUNNING → 失败(可重试且未超限) → FAILED → (退避) → 置 PENDING → attempt=1 RUNNING ...
attempt=N 失败且超限 → FAILED + finished_at → run=FAILED
不可重试(4xx / NonRetryableStepError) → 立即 FAILED（不消耗重试次数）
```

这样设计的理由：

- 聚合在一条记录上，`GET /v1/runs/{id}` 与导出天然呈现"每步最新状态 + 重试次数"；
- `attempt` 可观测，便于排查"重试几次后失败"；
- `FAILED → RUNNING` 是合法边，所以人工 `resume` 能直接重跑失败步骤。

---

## 8. 边界与已知取舍

1. **不实现确定性回放**：恢复只做状态推断，不重放历史决策；符合 MVP 边界。
2. **审批无超时**：`SUSPENDED` 可无限期等待，超时策略由上层（L4）负责；
   若需要，可在 `ApprovalRequest.expires_at` 上扩展。
3. **单进程执行**：`asyncio` 单进程足够支撑 MVP，无分布式 worker 与租约锁；
   多副本部署时需引入 `run` 级租约（不在 MVP 内）。
4. **状态机不落库为枚举约束**：DB 层存 TEXT，合法值由应用层枚举兜底，
   便于后期扩展状态而无需迁移枚举类型。
