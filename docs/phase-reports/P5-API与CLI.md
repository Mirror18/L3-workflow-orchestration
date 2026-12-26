# P5 阶段报告：Cron 定时调度、REST API 与 CLI 工具

- **阶段**：P5（Cron 调度器、REST API 与 CLI）
- **日期**：2026-12-27
- **状态**：✅ 已完成
- **测试结果**：`208 passed, 1 skipped`（累计）

---

## 1. 目标

1. **Cron 调度器** `scheduler/cron.py`：基于 `croniter` 计算调度计划并定时触发；
   支持注册、激活、暂停。
2. **FastAPI 接口层** `api/`：`app.py`（create_app / lifespan / healthz）、
   `workflows.py`、`runs.py`、`approvals.py`、`schedules.py`。
3. **CLI `wf`** `cli.py` + `__main__.py`：`check` / `run` / `serve` / `resume` /
   `approve` / `export`。
4. **测试**：`test_api.py`、`test_cli.py`、`test_scheduler.py`。

---

## 2. 做了什么

### 2.1 新增文件

| 文件 | 职责 |
|---|---|
| `workflow_engine/scheduler/cron.py` | `CronScheduler`、`validate_cron`、`compute_next_run`、`is_due` |
| `workflow_engine/api/errors.py` | 统一错误结构 `{"error": {message,type,code}}` |
| `workflow_engine/api/workflows.py` | `POST/GET /v1/workflows`、`GET /v1/workflows/{id}` |
| `workflow_engine/api/runs.py` | 触发运行、列表、详情、export、resume |
| `workflow_engine/api/approvals.py` | `POST /v1/runs/{run_id}/approvals/{step_id}` |
| `workflow_engine/api/schedules.py` | 调度注册/列表/查询/激活/暂停/手动触发 |
| `workflow_engine/api/app.py` | `create_app` 工厂、lifespan、`GET /healthz` |
| `workflow_engine/cli.py` | `wf` 六个子命令 + `build_parser` |
| `workflow_engine/__main__.py` | `python -m workflow_engine` 入口 |

### 2.2 接口契约对照（`docs/integration.md` §3 L3）

| 契约端点 | 实现 |
|---|---|
| `GET /healthz` | ✅ 返回 `{"status":"ok","layer":"L3","database":...}` |
| `POST /v1/workflows` | ✅ 支持完整 DSL JSON 或 `{"yaml": "..."}` |
| `POST /v1/workflows/{id}/runs` | ✅ 返回 `{run_id, status, trace_id, current_step}` |
| `GET /v1/runs/{run_id}` | ✅ 状态 + 每步输入输出 + `pending_approvals` |
| `POST /v1/runs/{run_id}/approvals/{step_id}` | ✅ `approve`/`reject` + comment/approver |
| `POST /v1/schedules` | ✅ 注册 cron 调度 |
| `GET /v1/runs/{run_id}/export` | ✅ 含 `exported_at` 全量明细 |
| CLI `wf run <workflow.yaml>` | ✅ 本地运行并打印轨迹 |

### 2.3 关键设计

- **应用工厂**：`create_app(settings, service=..., scheduler=...)` 支持依赖注入，
  lifespan 内 `service.initialize()`，可选启动 cron 后台轮询；`/healthz` 返回存储类型。
- **错误处理**：所有 4xx/5xx 统一 `{"error": {"message","type","code"}}`；
  注册非法 DSL → 400，未知资源 → 404，状态冲突 → 409。
- **X-Trace-Id 穿透**：`POST /v1/workflows/{id}/runs` 优先取请求头，其次 body，
  缺失时生成 `tr_<16hex>`，写入运行实例与全部 Trace 事件。
- **调度器**：`CronScheduler.register/activate/pause/list/tick/start/stop`；
  `tick()` 仅触发 `is_active` 且 `now >= next_run_at` 的调度；
  `fire()` 调用注入触发器（`service.start_run`），随后更新 `last_run_at` 并推进
  `next_run_at`。
- **CLI**：`check` 校验配置/存储/Trace 目录并探测 L1/L2 可达性（不可达仅 WARN，
  允许 mock 独立运行）；`run` 注册+运行+打印轨迹（`--json` 输出完整详情）；
  `approve` 支持 `--decision/--comment/--approver`；`export` 支持 stdout 或 `-o` 文件。
- **serve 的事件循环**：`uvicorn.run` 自带事件循环，因此 `serve` 分支在主入口中
  同步调用（不经 `asyncio.run`）。

---

## 3. 遇到的问题与解决

### 问题 1：`wf serve` 崩溃 —— asyncio.run 嵌套事件循环
- **现象**：`python -m workflow_engine serve` 启动即抛
  `RuntimeError: asyncio.run() cannot be called from a running event loop`，
  HTTP 服务无法起，`test_serve_command_boots_http_server` 20 秒超时。
- **根因**：所有子命令统一用 `asyncio.run(args.func(args))` 执行，而 `cmd_serve`
  内部调用 `uvicorn.run(...)`（其内部再次调用 `asyncio.run`）。
- **解决**：`cmd_serve` 改为同步函数；`main` 中对 `serve` 分支直接调用
  `args.func(args)`，其余命令仍走 `asyncio.run`。测试改为真实子进程启服 +
  轮询 `GET /healthz` 断言 200 后 `terminate` 收尾。

### 问题 2：`load_settings(host=None, port=None)` 覆盖导致校验失败
- **现象**：初版 `cmd_serve` 写 `load_settings(host=args.host or None, ...)`，
  显式传 `None` 会覆盖默认值。
- **解决**：改为仅在参数非空时放入 `overrides` 字典再 `load_settings(**overrides)`。

### 问题 3：审批 API 测试断言"deny 未执行"失败
- **现象**：`test_approval_flow_via_api` 中 approve 后 `deny` 步骤也被执行了。
- **根因**：测试工作流定义里 `deny` 是 `happy` 之后的顺序步骤（`happy` 未设置
  `next`，执行器按声明顺序推进到 `deny`），属工作流定义缺陷而非引擎 bug。
- **解决**：测试工作流中给 `happy` 显式设置 `"next": "END"`，使 approve 分支
  到达工作流终点。

### 问题 4：`wf export -o file` 输出混杂导致 JSON 解析失败
- **现象**：`test_export_command_to_file` 中 `json.loads(capsys.readouterr().out)`
  解析失败——stdout 里先有 `[OK] 已导出到 ...` 再跟 JSON 正文。
- **解决**：测试在 `-o` 分支后先 `capsys.readouterr()` 清空输出，再单独测试
  stdout 分支的纯 JSON 输出（设计上 `-o` 与 stdout 互斥）。

### 问题 5：API 层的 `HTTPException` 与自建错误结构混用
- **现象**：直接抛 `HTTPException` 会产生 `{"detail": ...}`，与规范要求的
  `{"error": {...}}` 不一致。
- **解决**：路由中不抛 `HTTPException`，统一返回 `errors.bad_request/not_found/conflict`
  构造的 `JSONResponse`，并注册全局异常兜底处理器。

---

## 4. 验收对照

| P5 DoD | 结果 |
|---|---|
| 服务在 8300 端口提供全部契约接口，健康检查返回 200 | ✅ `test_serve_command_boots_http_server` 真实起服 + `/healthz` 200 |
| FastAPI TestClient 全量测试状态码与异常响应 | ✅ `test_api.py` 16 项（400/404/409/500 路径） |
| CLI 可独立运行指定 YAML 工作流文件 | ✅ `test_run_command_completes_workflow` |
| CLI `check/run/serve/resume/approve/export` 全部可用 | ✅ `test_cli.py` 13 项 |
| Cron 表达式解析与定时触发记录 | ✅ `test_scheduler.py` 12 项（validate/compute/is_due/fire/tick/loop） |
| 运行详情与导出正常 | ✅ `test_start_run_and_fetch_detail` / `test_export_command_to_file` |
