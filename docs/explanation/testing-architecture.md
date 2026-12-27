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
| 单元测试 | DSL 解析/校验、表达式求值/模板、状态机转换矩阵、重试策略、cron 计算、Trace 格式、幂等键生成 | `unit/test_parser.py`、`unit/test_expression.py`、`unit/test_state_machine.py`、`integration/test_retry.py`、`integration/test_scheduler.py`（纯函数部分）、`unit/test_trace.py`、`integration/test_idempotency.py`（纯逻辑） |
| 集成测试 | PostgreSQL Store/并发锁/事务、执行器各步骤类型、审批、并行、幂等、调度、API、CLI | `integration/test_store.py`、`integration/test_executor.py`、`integration/test_steps.py`、`integration/test_approval.py`、`integration/test_parallel.py`、`integration/test_idempotency.py`、`integration/test_scheduler.py`、`integration/test_api.py`、`integration/test_cli.py`、`integration/test_durable_recovery.py` |
| 端到端（e2e） | BOUNDARY 六项验收、示例工作流、mock L1 网关、真实服务子进程启动与 HTTP 契约 | `e2e/test_e2e_integration.py`（`pytestmark = pytest.mark.e2e`） |

`pytest.ini` 注册 `unit` / `integration` / `e2e` 标记。

## 3. 测试目录架构

```text
L3-workflow-orchestration/
├── pytest.ini
├── migrations/V1__init_schema.sql     # 测试 schema l3_test 的 DDL 来源
└── tests/
    ├── __init__.py
    ├── conftest.py                    # l3_test 建表/逐用例 TRUNCATE/session 删除；store、工厂、配置、Trace
    ├── helpers/
    │   ├── __init__.py
    │   └── _crash_worker.py           # 独立进程 worker（kill -9 恢复测试；连接 l3_test）
    ├── unit/                          # 纯逻辑：配置、DSL 解析、表达式、状态机、Trace
    │   ├── test_config.py
    │   ├── test_parser.py
    │   ├── test_expression.py
    │   ├── test_state_machine.py
    │   └── test_trace.py
    ├── integration/                   # PG Store、执行器、步骤、审批、并行、重试、幂等、调度、API、CLI、恢复
    │   ├── test_store.py
    │   ├── test_executor.py
    │   ├── test_steps.py
    │   ├── test_approval.py
    │   ├── test_parallel.py
    │   ├── test_retry.py
    │   ├── test_idempotency.py
    │   ├── test_scheduler.py
    │   ├── test_api.py
    │   ├── test_cli.py
    │   └── test_durable_recovery.py
    └── e2e/                           # BOUNDARY 验收、示例工作流、mock L1、子进程 serve 契约
        └── test_e2e_integration.py
```

> 目录按 `unit/`、`integration/`、`e2e/` 分层组织；公共夹具在 `tests/conftest.py`，替身在 `tests/stubs/` / `tests/fakes.py`，辅助脚本在 `tests/helpers/`。pytest 从 `tests/` 递归收集。

## 4. 覆盖重点

- **Durable/一致性**：Checkpoint 同事务写 step+run、并发状态更新基于条件 UPDATE、崩溃后状态推断与恢复路径；
- **幂等与重试**：幂等键 `run_id + step_id + 参数摘要`、并发冲突、FAILED 可重试、重试退避不睡眠（测试置 0）；
- **审批与并行**：SUSPENDED 幂等、重复 resume 不重复建审批、reject 分支、并行分支失败传播与独立持久化；
- **调度**：cron 边界、时区 UTC、到期扫描、MQ 未启用时使用触发回调路径；
- **API/CLI**：HTTP 错误码映射、导出结构、Trace 头传播、CLI 退出码与 JSON 输出；
- **恢复**：真实 `SIGKILL` 子进程测试验证「不是内存假恢复」。

## 5. 扩展规范

- 新增步骤类型：在对应 `integration/test_steps.py` 增加成功/失败/不可重试/幂等/Trace 用例；涉及新状态转换同步更新 `unit/test_state_machine.py`；
- 修改执行/恢复逻辑：必须补 `integration/test_durable_recovery.py` 的崩溃/恢复用例，并保留真实子进程 kill 测试；
- 存储 schema 变更：新增 `migrations/V*.sql`，并更新 `tests/conftest.py` 读取路径（自动应用全部迁移时保持顺序）；
- 新增外部依赖调用：优先用 `httpx.MockTransport`/注入函数，保证测试无网络、无外部 MQ。
