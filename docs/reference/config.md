# 配置与环境变量参考手册

> 实现：`workflow_engine/config.py`（`Settings` / `load_settings`）。
> 完整可复制的示例文件见 [`../config.example.toml`](../config.example.toml)。

---

## 1. 配置优先级

```
显式 overrides 参数  >  环境变量  >  TOML 配置文件  >  内置默认值
```

- TOML 文件路径：`AICODING_CONFIG` 环境变量，或 `load_settings(config_path=...)`；
- 环境变量值为空字符串视为「未设置」（`gateway_key` 除外，视为 `None`）；
- 未知配置字段（`extra="forbid"`）→ `ConfigError`。

---

## 2. 环境变量一览

| 环境变量 | 配置字段 | 默认值 | 校验 |
|---|---|---|---|
| `AICODING_CONFIG` | —（TOML 路径） | 无 | 文件必须存在且为合法 TOML |
| `AICODING_WORKFLOW_HOST` | `host` | `127.0.0.1` | — |
| `AICODING_WORKFLOW_PORT` | `port` | `8300` | 1–65535 |
| `AICODING_MAX_STEPS_PER_RUN` | `max_steps_per_run` | `1000` | ≥1 |
| `AICODING_L3_DATABASE_URL` / `DATABASE_URL` | `database_url` | `postgresql://aicoding:aicoding@127.0.0.1:55432/aicoding` | 仅支持 `postgresql://` / `postgres://` |
| `AICODING_L3_DB_SCHEMA` | `db_schema` | `l3` | 本层 schema（Flyway 迁移） |
| `AICODING_RABBITMQ_URL` | `mq_url` | 空（禁用 MQ） | `amqp://...` 时启用事件发布与定时任务队列 |
| `AICODING_GATEWAY_URL` | `gateway_url` | `http://127.0.0.1:8100/v1` | 必须 `http://` 或 `https://`，尾部 `/` 自动去除 |
| `AICODING_GATEWAY_KEY` | `gateway_key` | `None` | 可空 |
| `AICODING_AGENT_URL` | `agent_url` | `http://127.0.0.1:8200` | 同上 |
| `AICODING_DEFAULT_MODEL` | `default_model` | `qwen3-0.6b` | — |
| `AICODING_REQUEST_TIMEOUT_SECONDS` | `request_timeout_seconds` | `60.0` | >0 |
| `AICODING_HTTP_TIMEOUT_SECONDS` | `http_timeout_seconds` | `30.0` | >0 |
| `AICODING_RETRY_BACKOFF_SECONDS` | `default_retry_backoff_seconds` | `0.0` | ≥0 |
| `AICODING_TRACE_DIR` | `trace_dir` | `./traces` | 目录自动创建 |

---

## 3. TOML 分组映射

TOML 支持分组写法（也支持扁平键直接写在一层）：

| TOML 路径 | 配置字段 |
|---|---|
| `[server] host` / `port` / `max_steps_per_run` | `host` / `port` / `max_steps_per_run` |
| `[database] url`（或 `database_url`） | `database_url` |
| `[services] gateway_url` / `gateway_key` / `agent_url` | 同名 |
| `[services] default_model` / `request_timeout_seconds` / `http_timeout_seconds` | 同名 |
| `[services] default_retry_backoff_seconds` | `default_retry_backoff_seconds` |
| `[trace] trace_dir` | `trace_dir` |

---

## 4. 数据库 URL 形式

| URL | 说明 |
|---|---|
| `postgresql://user:pass@host:55432/aicoding` | 共享 PostgreSQL 库；schema 由 `db_schema` 指定 |
| `postgresql://user:pass@host:5432/wf` | PostgreSQL（asyncpg 连接池 min 1 / max 10） |

---

## 5. 错误类型

`ConfigError(ValueError)`：配置文件缺失/Toml 语法错误/字段校验失败/未知字段。
CLI `wf check` 捕获后打印 `[FAIL] 配置校验失败: ...` 并返回退出码 1。

---

## 6. 测试相关环境变量

| 变量 | 用途 |
|---|---|
| `AICODING_TEST_POSTGRES_URL` | 设置后启用 `tests/test_store.py` 的真实 PostgreSQL 集成测试（否则跳过） |
| `AICODING_RETRY_BACKOFF_SECONDS=0` | 测试中把重试退避置 0 以加速 |
