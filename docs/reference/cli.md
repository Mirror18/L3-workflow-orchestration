# CLI 命令参考手册（`wf`）

> 实现：`workflow_engine/cli.py`。入口：`python -m workflow_engine <command>` 或安装后 `wf <command>`。
> 配置全部来自环境变量（见 `config.md`／`config.example.toml`）。

---

## 全局

所有命令默认读取环境变量：`DATABASE_URL`、`AICODING_TRACE_DIR`、
`AICODING_GATEWAY_URL/KEY`、`AICODING_AGENT_URL`。

退出码：`0` 成功；`1` 失败（解析错误、资源不存在、运行未完成）。

---

## `wf check`

环境检查：配置校验 → 存储初始化 → Trace 目录 → L1/L2 可达性。

```bash
python -m workflow_engine check
```

输出示例：

```
[OK] 配置加载成功: port=8300 db=postgresql schema=l3
[OK] 存储初始化成功: postgresql
[OK] Trace 目录可用: ./traces
[WARN] L1 模型网关 不可达（可用 mock 步骤独立运行）: http://127.0.0.1:8100/v1/models (...)
[WARN] L2 Agent 运行时 不可达（可用 mock 步骤独立运行）: http://127.0.0.1:8200/healthz (...)
环境检查完成。
```

- L1/L2 不可达只输出 `[WARN]`，**不**导致退出码非 0（可独立运行 mock 工作流）。
- 配置非法或存储初始化失败 → 退出码 1。

---

## `wf run <workflow.yaml>`

本地注册并运行工作流文件，打印执行轨迹。

| 参数 | 说明 |
|---|---|
| `<workflow.yaml>` | 工作流文件路径（`.json` 按 JSON 解析，其它按 YAML） |
| `--input, -i <json>` | 运行输入（JSON 字符串），落入 `run.context.inputs` |
| `--json` | 输出完整 JSON 详情（`run` + `steps` + `approvals`） |

```bash
wf run examples/workflows/simple_llm_tool.yaml
wf run examples/workflows/hitl_approval.yaml --input '{"version":"v1"}' --json
```

输出（摘要模式）：

```
run_id: run_…  workflow: wf_…  status: COMPLETED
  - [COMPLETED       ] s1 (tool) attempt=0 output={"sum": 3}
  - [COMPLETED       ] s2 (tool) attempt=0 output={"sum": 13}
```

运行停在审批步骤时 `status: SUSPENDED` 并列出 `! 待审批 step=... approval_id=...`。

退出码：`0` 当 `COMPLETED` 或 `SUSPENDED`；`1` 当 `FAILED`／解析失败／输入非法。

---

## `wf serve`

启动 HTTP API 服务（默认 `127.0.0.1:8300`），并启用 Cron 后台轮询。

| 参数 | 说明 |
|---|---|
| `--host <addr>` | 监听地址（默认取配置 `host`，即 127.0.0.1） |
| `--port <int>` | 端口（默认取配置 `port`，即 8300） |

```bash
wf serve
wf serve --host 0.0.0.0 --port 8300
```

> 实现细节：`serve` 在主入口中**同步**执行（`uvicorn.run` 自己管理事件循环），
> 不经 `asyncio.run`，否则会抛 `asyncio.run() cannot be called from a running event loop`。

---

## `wf resume <run_id>`

断点续跑指定运行实例：跳过已完成步骤，从断点继续。

| 参数 | 说明 |
|---|---|
| `<run_id>` | 运行实例 ID |
| `--json` | 输出完整 JSON 详情 |

```bash
wf resume run_3f9a1c2b7d4e5a01
```

- 对 `FAILED` 运行：重新执行失败步骤（支持人工介入后的重跑）；
- 对 `RUNNING`（崩溃现场）：从孤儿步骤继续；
- 对 `SUSPENDED` 且审批待决：保持挂起返回（不重复创建审批请求）；
- 对 `COMPLETED`：幂等返回，不重跑任何步骤。

退出码：`0` 当 `COMPLETED`/`SUSPENDED`；`1` 当 `FAILED` 或运行不存在。

---

## `wf approve <run_id> <step_id>`

提交人工审批决策并唤醒运行。

| 参数 | 说明 |
|---|---|
| `<run_id>` | 运行实例 ID |
| `<step_id>` | 审批步骤 ID |
| `--decision approve\|reject` | 必填，审批决策 |
| `--comment <text>` | 可选，审批备注 |
| `--approver <name>` | 可选，审批人 |
| `--json` | 输出完整 JSON 详情 |

```bash
wf approve run_3f9a1c2b7d4e5a01 gate --decision approve --comment "同意" --approver alice
wf approve run_3f9a1c2b7d4e5a01 gate --decision reject --comment "金额超限"
```

拒绝且未配置 `reject_target` 时，运行置 `FAILED`（`error` 说明原因）。

退出码：`0` 提交成功（无论 approve/reject）；`1` 运行/审批不存在或决策非法。

---

## `wf export <run_id>`

导出运行全量执行明细（运行 + 步骤 + 审批 + `exported_at`）。

| 参数 | 说明 |
|---|---|
| `<run_id>` | 运行实例 ID |
| `--output, -o <path>` | 写入 JSON 文件（缺省打印到 stdout） |

```bash
wf export run_3f9a1c2b7d4e5a01 --output export.json
```

退出码：`0` 成功；`1` 运行不存在。

---

## 常见工作流

```bash
# 1. 环境检查
wf check

# 2. 起服务（另一终端）
wf serve

# 3. 注册工作流（走 API，也可用 wf run 本地执行）
curl -X POST http://127.0.0.1:8300/v1/workflows \
  -H 'Content-Type: application/json' \
  -d '{"yaml": "name: t\nsteps:\n  - {id: s1, type: tool, params: {tool: echo}}\n"}'

# 4. 触发运行
curl -X POST http://127.0.0.1:8300/v1/workflows/<wf_id>/runs -d '{}'

# 5. 审批（若 SUSPENDED）
wf approve <run_id> gate --decision approve

# 6. 导出
wf export <run_id> -o run.json
```
