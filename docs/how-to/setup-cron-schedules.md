# 如何配置 Cron 定时调度触发工作流

> 目标：让工作流按 cron 表达式定时自动执行。

---

## 1. 通过 REST API 注册

```bash
curl -X POST http://127.0.0.1:8300/v1/schedules \
  -H 'Content-Type: application/json' \
  -d '{
        "workflow_id": "wf_a1b2c3d4",
        "cron_expr": "0 8 * * *",
        "inputs": {"report_date": "today"}
      }'
```

响应（`ScheduleRecord`）：

```json
{
  "schedule_id": "sch_…", "workflow_id": "wf_a1b2c3d4",
  "cron_expr": "0 8 * * *", "is_active": true,
  "input_json": {"report_date": "today"},
  "last_run_at": null, "next_run_at": "2026-12-28T08:00:00Z",
  "created_at": "2026-12-27T00:00:00Z"
}
```

> `workflow_id` 必须已注册，否则 404；`cron_expr` 非法 → 400。

---

## 2. 通过代码注册（本地/脚本）

```python
from workflow_engine.scheduler.cron import CronScheduler

scheduler = CronScheduler(
    service.store,
    trigger=lambda wf_id, inputs: service.start_run(wf_id, inputs=inputs),
)
record = await scheduler.register("wf_a1b2c3d4", "0 8 * * *", inputs={"k": "v"})
```

`trigger` 回调接收 `(workflow_id, inputs)`，返回运行实例（或无返回值）。

---

## 3. 管理操作

```bash
curl http://127.0.0.1:8300/v1/schedules                     # 列表
curl 'http://127.0.0.1:8300/v1/schedules?active_only=true'  # 仅活跃
curl -X POST http://127.0.0.1:8300/v1/schedules/<id>/pause
curl -X POST http://127.0.0.1:8300/v1/schedules/<id>/activate
curl -X POST http://127.0.0.1:8300/v1/schedules/<id>/fire    # 立即手动触发一次
```

`fire` 是运维/验证入口：不等 cron 到期立刻跑一次，并推进 `last_run_at` 与 `next_run_at`。

---

## 4. cron 表达式语法

标准 5 字段：`分 时 日 月 周`

| 表达式 | 含义 |
|---|---|
| `*/5 * * * *` | 每 5 分钟 |
| `0 8 * * *` | 每天 08:00 UTC |
| `30 9 * * 1-5` | 工作日 09:30 UTC |
| `0 0 1 * *` | 每月 1 日 00:00 UTC |

> 所有时间均为 **UTC**（`next_run_at` 格式 `YYYY-MM-DDTHH:MM:SSZ`）。
> 需要北京时间请换算（如 `0 0 * * *` = 北京时间 08:00）。

非法表达式（如 `not-a-cron`、`99 * * * *`）抛 `ScheduleError`，API 返回 400。

---

## 5. 触发机制

`wf serve` 启动时会在 lifespan 内启动后台轮询任务（`CronScheduler.start()`，默认 1s 一次
`tick()`）：

```
tick() → 遍历 is_active 的调度 → is_due?(now >= next_run_at)
       → fire()：调用 trigger 启动运行 → 更新 last_run_at 与 next_run_at
```

关键语义：

- **暂停的调度不触发**（`is_active=False`）；
- 触发后 `next_run_at` 立即推进到下一个周期，因此同一时刻不会重复触发；
- 单次 tick 中的异常不终止轮询循环（`tick` 内部捕获）。

---

## 6. 验证（不等待真实时间）

```python
from datetime import UTC, datetime

# 未到期 → 不触发
assert await scheduler.tick(now=datetime(2026, 12, 27, 7, 0, 0, tzinfo=UTC)) == []

# 到期 → 触发一次
fired = await scheduler.tick(now=datetime(2026, 12, 27, 8, 1, 0, tzinfo=UTC))
assert len(fired) == 1 and fired[0]["status"] == "COMPLETED"
```

参考测试：`tests/test_scheduler.py`（12 项）、
`tests/test_e2e_integration.py::test_boundary_5_cron_schedule_triggers`。

---

## 7. 注意事项

- 调度记录存在 `schedules` 表；PostgreSQL/SQLite 均可；
- 调度触发的运行与手动运行**完全等价**（同样有 checkpoint、Trace、幂等）；
- 崩溃恢复后 `next_run_at` 仍保留在库中，重启会继续按计划触发。
