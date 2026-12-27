# L3 工作流编排 · 测试设计文档

> 说明 L3 测试设计、目录架构、隔离方案与扩展规范。
> 入口：`cd L3-workflow-orchestration && .venv/bin/python -m pytest -q`（或根目录 `./scripts/test-all.sh`）。

## 1. 设计原则

1. **以「可恢复 Durable 执行」为中心**：
   - 状态机合法/非法转换穷举；
   - 每个步骤完成后的 Checkpoint 原子落库；
   - 进程被 `SIGKILL` 后重启用同一 PostgreSQL 测试 schema 恢复，已完成步骤不重跑、副作用工具通过幂等键复用结果。
2. **真实存储、可控外部节点**：
   - 存储统一使用真实 PostgreSQL `l3_test` schema（`asyncpg` 连接池，DDL 来源 `migrations/V1__init_schema.sql`）；
   - L1/L2/HTTP 工具通过 `httpx.MockTransport` 或注入 `tools` 字典替身模拟；
   - RabbitMQ 在测试中默认禁用（`AICODING_RABBITMQ_URL` / `AICODING_MQ_URL` 被清空），消息发布/定时入队用本地回调测试；
     生产 MQ 路径通过真实服务启动验证，不要求单元测试依赖 MQ。
3. **CLI/HTTP/核心服务同契约**：同一套 `WorkflowService` 同时被解析器测试、执行器测试、API 测试、CLI 测试覆盖，
   外部行为通过 FastAPI `TestClient`/`CliRunner`/真实子进程验证。
4. **隔离**：每用例前后 TRUNCATE 全部 6 张表；session 结束 DROP `l3_test`；Trace 写 `tmp_path`。

## 2. 测试分层与标记

| 层级 | 目标 | 文件 |
|---|---|---|
| 单元测试 | DSL 解析/校验、表达式求值/模板、状态机转换矩阵、重试策略、cron 计算、Trace 格式、幂等键生成 | `test_parser.py`、`test_expression.py`、`test_state_machine.py`、`test_retry.py`、`test_scheduler.py`（纯函数部分）、`test_trace.py`、`test_idempotency.py`（纯逻辑） |
| 集成测试 | PostgreSQL Store/并发锁/事务、执行器各步骤类型、审批、并行、幂等、调度、API、CLI | `test_store.py`、`test_executor.py`、`test_steps.py`、`test_approval.py`、`test_parallel.py`、`test_idempotency.py`、`test_scheduler.py`、`test_api.py`、`test_cli.py`、`test_durable_recovery.py` |
| 端到端（e2e） | BOUNDARY 六项验收、示例工作流、mock L1 网关、真实服务子进程启动与 HTTP 契约 | `test_e2e_integration.py`（`pytestmark = pytest.mark.e2e`） |

`pytest.ini` 注册 `unit` / `integration` / `e2e` 标记。

## 3. 测试目录架构

```text
L3-workflow-orchestration/
├── pytest.ini
├── migrations/V1__init_schema.sql     # 测试 schema l3_test 的 DDL 来源
└── tests/
    ├── conftest.py                    # l3_test 建表/逐用例 TRUNCATE/session 删除；store、make_test_store、配置与 Trace 夹具
    ├── _crash_worker.py               # 独立进程工作流 worker（kill -9 恢复测试用；通过环境变量连接 l3_test）
    ├── test_parser.py                 # YAML/JSON DSL 解析、语法错误、结构校验、环检测、分支/并行校验、拓扑排序
    ├── test_expression.py             # 比较/逻辑/成员/三元表达式、模板渲染、未定义引用、危险表达式拦截
    ├── test_state_machine.py          # Run 6 状态、Step 7 状态的全部合法/非法转换矩阵、终态判定
    ├── test_store.py                  # PG Store CRUD、checkpoint 原子性、并发状态更新、JSONB 嵌套往返、幂等/审批/调度存储
    ├── test_idempotency.py            # 参数摘要稳定、键生成、PENDING/COMPLETED/FAILED 生命周期、缓存复用与冲突
    ├── test_retry.py                  # 重试退避计算、最大重试、不可重试错误、超时可重试、手动 resume 重跑
    ├── test_executor.py               # 线性/条件工作流执行、上下文回填、注册更新、Trace 事件
    ├── test_steps.py                  # llm / tool(本地/HTTP/自定义/幂等) / agent / condition 步骤与错误处理
    ├── test_approval.py               # 审批挂起、approve 唤醒、reject 目标分支、无目标失败、错误码、Trace
    ├── test_parallel.py               # 并行分支并发/失败/单分支/分支内串行/步骤持久化/无 runner 降级
    ├── test_scheduler.py              # cron 校验/下次时间/到期判断、注册/激活/暂停、fire/tick、后台循环启停
    ├── test_durable_recovery.py       # 崩溃模拟、恢复管理器、未完成 run 检测、幂等复用、Suspended 恢复、真实 kill -9 重启
    ├── test_api.py                    # FastAPI：workflow 注册/查询、触发/详情/导出/恢复/取消、审批、调度 CRUD、错误码
    ├── test_cli.py                    # wf check/run/resume/approve/export/serve 子命令、JSON 输出与退出码
    ├── test_trace.py                  # trace_id 归一化、workflow/step/approval 事件字段、JSONL 追加与目录创建
    └── test_e2e_integration.py        # BOUNDARY 验收 1–6、示例工作流、mock L1 网关、子进程 serve 契约
```

### 关键夹具与隔离

- `tests/conftest.py`
  - `TEST_DB_URL` / `TEST_SCHEMA=l3_test`；session 启动用 `migrations/V1__init_schema.sql` 重建 `l3_test`，结束 DROP；
  - autouse `_clean_tables`：每用例前后 `TRUNCATE workflows, workflow_runs, step_runs, approvals,
    idempotency_records, schedules CASCADE`；
  - `store`：已 `initialize()` 的 `PostgresStore`，测试结束 `close()`；`make_test_store()`：等价工厂；
  - `trace_writer` / `tmp_trace_dir`：临时目录 Trace；`test_settings`：指向测试库和临时 Trace 的 `Settings`；
  - 测试进程清除 `AICODING_RABBITMQ_URL`/`AICODING_MQ_URL`，避免外部 MQ 影响测试。
- `tests/_crash_worker.py`
  - 由 `test_durable_recovery.py` / `test_e2e_integration.py` 通过 `python -m tests._crash_worker <trace_dir> <counter_log>` 启动；
  - 使用同一测试 schema 执行三步工作流；父进程等待其进入耗时的第 2 步后 `SIGKILL`，再新建 `WorkflowService` 恢复，
    通过外部计数日志断言 s1 未重跑、s2 重试完成。
- 网络替身：`httpx.MockTransport` 模拟 L1 OpenAI 网关与 L2 Agent 响应；本地 `tools` 字典注入工具函数。

## 4. 覆盖重点

- **Durable/一致性**：Checkpoint 同事务写 step+run、并发状态更新基于条件 UPDATE、崩溃后状态推断与恢复路径；
- **幂等与重试**：幂等键 `run_id + step_id + 参数摘要`、并发冲突、FAILED 可重试、重试退避不睡眠（测试置 0）；
- **审批与并行**：SUSPENDED 幂等、重复 resume 不重复建审批、reject 分支、并行分支失败传播与独立持久化；
- **调度**：cron 边界、时区 UTC、到期扫描、MQ 未启用时使用触发回调路径；
- **API/CLI**：HTTP 错误码映射、导出结构、Trace 头传播、CLI 退出码与 JSON 输出；
- **恢复**：真实 `SIGKILL` 子进程测试验证「不是内存假恢复」。

## 5. 扩展规范

- 新增步骤类型：在对应 `test_steps.py` 增加成功/失败/不可重试/幂等/Trace 用例；涉及新状态转换同步更新 `test_state_machine.py`；
- 修改执行/恢复逻辑：必须补 `test_durable_recovery.py` 的崩溃/恢复用例，并保留真实子进程 kill 测试；
- 存储 schema 变更：新增 `migrations/V*.sql`，并更新 `tests/conftest.py` 读取路径（自动应用全部迁移时保持顺序）；
- 新增外部依赖调用：优先用 `httpx.MockTransport`/注入函数，保证测试无网络、无外部 MQ。
