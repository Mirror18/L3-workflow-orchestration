# 快速入门：运行第一个 Durable 工作流

> Tutorial · 从零完成一次可持久化、可恢复、可审批的工作流执行。
> 预计耗时 5 分钟。需要可用 PostgreSQL（`scripts/infra-up.sh` 提供），不需要 L1/L2 就绪。

---

## 1. 准备环境

```bash
cd L3-workflow-orchestration
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

验证环境（需可用的 PostgreSQL；连接串来自 Nacos 或 `AICODING_L3_DATABASE_URL`）：

```bash
.venv/bin/python -m workflow_engine check
```

看到 `[OK] 存储初始化成功: postgresql` 与 `[OK] Trace 目录可用: ./traces` 即可。
L1/L2 显示 `[WARN] 不可达` 属正常——本教程使用的示例工作流不依赖它们。

---

## 2. 运行第一个工作流（离线可跑）

```bash
.venv/bin/python -m workflow_engine run examples/workflows/durable_retry.yaml
```

输出末尾应看到 `status: COMPLETED`，三个步骤（`first`、`flaky`、`final`）均为
`COMPLETED`，输出值依次累加（3 → 13 → 113）。

---

## 3. 运行并行工作流

```bash
.venv/bin/python -m workflow_engine run examples/workflows/parallel_research.yaml \
  --input '{"topic": "Durable"}'
```

三个分支（web/docs/news）并发执行，`summarize` 收到 `branch_count = 3`。

---

## 4. 体验人工审批（HITL）

```bash
# 触发运行：会停在审批步骤
.venv/bin/python -m workflow_engine run examples/workflows/hitl_approval.yaml \
  --input '{"version":"v1","change":"新增登录页"}' --json
```

记录输出中的 `run_id` 与 `status: SUSPENDED`，然后：

```bash
# 提交驳回 → 走 rollback 分支
.venv/bin/python -m workflow_engine approve <run_id> review_gate \
  --decision reject --comment "变更未评审"

# 导出执行记录
.venv/bin/python -m workflow_engine export <run_id>
```

---

## 5. 启动 HTTP 服务

```bash
.venv/bin/python -m workflow_engine serve --port 8300
```

另开终端：

```bash
curl http://127.0.0.1:8300/healthz
# {"status":"ok","layer":"L3","database":"postgresql","db_schema":"l3","trace_dir":"./traces"}

curl -X POST http://127.0.0.1:8300/v1/workflows \
  -H 'Content-Type: application/json' \
  -d '{"yaml":"name: t\nsteps:\n  - {id: s1, type: tool, params: {tool: echo, args: {hi: 1}}}\n"}'
# → {"workflow_id":"wf_...","name":"t","version":"1"}

curl -X POST http://127.0.0.1:8300/v1/workflows/<workflow_id>/runs -d '{}'
# → {"run_id":"run_...","status":"COMPLETED",...}

curl http://127.0.0.1:8300/v1/runs/<run_id>
```

---

## 6. 查看 Trace

```bash
cat traces/trace.jsonl | .venv/bin/python -m json.tool --json-lines | head -40
```

每条事件含 `trace_id` / `span_id` / `kind` / `latency_ms` 等 15 个标准字段，
同一次运行的 `workflow_run` 与 `workflow_step` 事件共享同一 `trace_id`。

---

## 7. 下一步

- 想知道 DSL 怎么写 → [`../reference/workflow-spec.md`](../reference/workflow-spec.md)
- 想配置审批/幂等/定时等具体场景 → [`../how-to/`](../how-to/README.md)
- 想理解恢复/幂等/状态机原理 → [`../explanation/`](../explanation/README.md)
