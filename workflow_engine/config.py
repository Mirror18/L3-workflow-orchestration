"""配置加载模块：环境变量 + 可选 TOML 配置文件，Pydantic 强校验。

优先级：环境变量 > TOML 配置文件 > 内置默认值。

环境变量：
    AICODING_WORKFLOW_HOST / PORT       服务监听地址（默认 127.0.0.1:8300）
    AICODING_L3_DATABASE_URL             postgresql://...（默认本地共享 PG 的 aicoding 库）
    AICODING_L3_DB_SCHEMA                schema（默认 l3）
    DATABASE_URL                         兼容旧名，等价 AICODING_L3_DATABASE_URL
    AICODING_GATEWAY_URL                 L1 模型网关（默认 http://127.0.0.1:8100/v1）
    AICODING_GATEWAY_KEY                 L1 鉴权 Key（可为空）
    AICODING_AGENT_URL                   L2 Agent 运行时（默认 http://127.0.0.1:8200）
    AICODING_TRACE_DIR                   Trace 目录（默认 ./traces）
    AICODING_CONFIG                      可选 TOML 配置文件路径
    AICODING_RABBITMQ_URL                RabbitMQ 连接串（设置后启用事件发布与定时任务队列）
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8300
DEFAULT_DB_URL = "postgresql://aicoding:aicoding@127.0.0.1:55432/aicoding"
DEFAULT_DB_SCHEMA = "l3"
DEFAULT_GATEWAY_URL = "http://127.0.0.1:8100/v1"
DEFAULT_AGENT_URL = "http://127.0.0.1:8200"
DEFAULT_TRACE_DIR = "./traces"


class ConfigError(ValueError):
    """配置校验或加载失败。"""


def _dotenv_values() -> dict[str, str]:
    """读取层根目录 .env，作为未显式设置时的本地兜底默认值。"""
    env_file = Path(__file__).resolve().parents[1] / ".env"
    values: dict[str, str] = {}
    if not env_file.is_file():
        return values
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            values[key] = value
    return values


class Settings(BaseModel):
    """运行时配置（强校验）。"""

    model_config = ConfigDict(extra="forbid")

    host: str = Field(default=DEFAULT_HOST, description="HTTP 服务监听地址")
    port: int = Field(default=DEFAULT_PORT, ge=1, le=65535, description="HTTP 服务端口")
    database_url: str = Field(default=DEFAULT_DB_URL, description="PostgreSQL 连接串")
    db_schema: str = Field(default=DEFAULT_DB_SCHEMA, description="本层 PostgreSQL schema")
    gateway_url: str = Field(default=DEFAULT_GATEWAY_URL, description="L1 模型网关 URL")
    gateway_key: str | None = Field(default=None, description="L1 鉴权 Key")
    default_model: str = Field(default="qwen3-0.6b", description="LLM 步骤默认模型名")
    agent_url: str = Field(default=DEFAULT_AGENT_URL, description="L2 Agent 运行时 URL")
    trace_dir: str = Field(default=DEFAULT_TRACE_DIR, description="Trace JSONL 输出目录")
    request_timeout_seconds: float = Field(default=60.0, gt=0, description="HTTP 调用超时秒数")
    http_timeout_seconds: float = Field(default=30.0, gt=0, description="工具 HTTP 调用超时秒数")
    default_retry_backoff_seconds: float = Field(
        default=0.0, ge=0.0, description="步骤默认重试基础退避秒数（测试可置 0）"
    )
    max_steps_per_run: int = Field(
        default=1000, ge=1, description="单次运行最大步进次数（防止无限循环）"
    )
    mq_url: str | None = Field(default=None, description="RabbitMQ URL；为空则禁用 MQ")
    ssrf_allowed_hosts: list[str] = Field(
        default_factory=list,
        description="SSRF 白名单：host 名或 origin（http://host:port）；内部可信回调（如 L4 回调）在此声明",
    )

    @field_validator("ssrf_allowed_hosts", mode="before")
    @classmethod
    def _parse_ssrf_allowed_hosts(cls, value: Any) -> list[str]:
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return [item.strip().lower() for item in value.split(",") if item.strip()]
        if isinstance(value, (list, tuple)):
            return [str(item).strip().lower() for item in value if str(item).strip()]
        raise ConfigError(f"ssrf_allowed_hosts 必须为逗号分隔字符串或列表: {value!r}")

    @field_validator("database_url")
    @classmethod
    def _check_database_url(cls, value: str) -> str:
        if not value or "://" not in value:
            raise ConfigError(f"database_url 非法: {value!r}，必须是 PostgreSQL 连接串")
        scheme = value.split("://", 1)[0]
        if scheme not in {"postgresql", "postgres"}:
            raise ConfigError(f"不支持的数据库协议: {scheme}（仅 postgresql）")
        return value

    @field_validator("db_schema")
    @classmethod
    def _check_schema(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or not cleaned.replace("_", "").isalnum():
            raise ConfigError(f"db_schema 非法: {value!r}")
        return cleaned

    @field_validator("mq_url")
    @classmethod
    def _check_mq_url(cls, value: str | None) -> str | None:
        if not value:
            return None
        if not value.startswith(("amqp://", "amqps://")):
            raise ConfigError(f"mq_url 必须以 amqp:// 或 amqps:// 开头: {value!r}")
        return value

    @field_validator("gateway_url", "agent_url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ConfigError(f"URL 必须以 http:// 或 https:// 开头: {value!r}")
        return value.rstrip("/")

    @property
    def is_postgres(self) -> bool:
        """当前配置是否指向 PostgreSQL。"""
        return self.database_url.startswith(("postgresql://", "postgres://"))



_TOML_ENV_KEYS = {
    "host": "AICODING_WORKFLOW_HOST",
    "port": "AICODING_WORKFLOW_PORT",
    "database_url": "AICODING_L3_DATABASE_URL",
    "db_schema": "AICODING_L3_DB_SCHEMA",
    "gateway_url": "AICODING_GATEWAY_URL",
    "gateway_key": "AICODING_GATEWAY_KEY",
    "default_model": "AICODING_DEFAULT_MODEL",
    "agent_url": "AICODING_AGENT_URL",
    "trace_dir": "AICODING_TRACE_DIR",
    "request_timeout_seconds": "AICODING_REQUEST_TIMEOUT_SECONDS",
    "http_timeout_seconds": "AICODING_HTTP_TIMEOUT_SECONDS",
    "default_retry_backoff_seconds": "AICODING_RETRY_BACKOFF_SECONDS",
    "max_steps_per_run": "AICODING_MAX_STEPS_PER_RUN",
    "mq_url": "AICODING_RABBITMQ_URL",
    "ssrf_allowed_hosts": "AICODING_SSRF_ALLOWED_HOSTS",
}


_NACOS_L3_KEYS = {
    "database_url": "aicoding.database.url",
    "db_schema": "aicoding.server.db-schema",
    "gateway_url": "aicoding.gateway-url",
    "gateway_key": "aicoding.gateway-key",
    "default_model": "aicoding.engine.default-model",
    "agent_url": "aicoding.agent-url",
    "request_timeout_seconds": "aicoding.engine.request-timeout-seconds",
    "http_timeout_seconds": "aicoding.engine.http-timeout-seconds",
    "default_retry_backoff_seconds": "aicoding.engine.default-retry-backoff-seconds",
    "max_steps_per_run": "aicoding.engine.max-steps-per-run",
    "ssrf_allowed_hosts": "aicoding.engine.ssrf-allowed-hosts",
}


def _nacos_layer_values() -> dict[str, Any]:
    """读取 Nacos l3.yaml 中已接入本层的字段（未配置 Nacos 返回空字典）。"""
    if not os.environ.get("AICODING_NACOS_SERVER", "").strip():
        return {}
    import sys
    from pathlib import Path as _Path

    _root = str(_Path(__file__).resolve().parents[2])
    if _root not in sys.path:
        sys.path.insert(0, _root)
    from platform_bridge import nacos_config

    flat = nacos_config.load("l3-workflow")
    out: dict[str, Any] = {}
    for field, nkey in _NACOS_L3_KEYS.items():
        val = flat.get(nkey)
        if val is not None and val != "":
            out[field] = val
    return out


def _load_toml(path: str | Path) -> dict[str, Any]:
    """读取 TOML 配置文件并返回扁平字典（支持 [server]/[database]/[services] 分组）。"""
    file_path = Path(path)
    if not file_path.exists():
        raise ConfigError(f"配置文件不存在: {file_path}")
    try:
        raw = tomllib.loads(file_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:  # pragma: no cover - 依赖异常信息
        raise ConfigError(f"TOML 解析失败: {exc}") from exc

    flat: dict[str, Any] = {}
    aliases = {
        "server.host": "host",
        "server.port": "port",
        "server.max_steps_per_run": "max_steps_per_run",
        "database.database_url": "database_url",
        "database.url": "database_url",
        "database.schema": "db_schema",
        "mq.url": "mq_url",
        "services.gateway_url": "gateway_url",
        "services.gateway_key": "gateway_key",
        "services.agent_url": "agent_url",
        "services.request_timeout_seconds": "request_timeout_seconds",
        "services.http_timeout_seconds": "http_timeout_seconds",
        "trace.trace_dir": "trace_dir",
    }
    for section, values in raw.items():
        if isinstance(values, dict):
            for key, value in values.items():
                dotted = f"{section}.{key}"
                flat[aliases.get(dotted, key)] = value
        else:
            flat[section] = values
    return flat


def load_settings(
    env: dict[str, str] | None = None,
    config_path: str | Path | None = None,
    **overrides: Any,
) -> Settings:
    """加载并校验配置。

    Args:
        env: 环境变量映射（默认 `os.environ`）。
        config_path: TOML 配置文件路径；缺省读取 `AICODING_CONFIG`。
        overrides: 直接覆盖项（最高优先级）。

    Returns:
        校验通过的 `Settings` 实例。

    Raises:
        ConfigError: 配置项缺失/类型非法/校验失败。
    """
    dotenv = _dotenv_values() if env is None else {}
    environment = dict(os.environ if env is None else env)
    path_env = {**dotenv, **environment} if env is None else environment
    merged: dict[str, Any] = {}

    toml_path = config_path or path_env.get("AICODING_CONFIG")
    if toml_path:
        merged.update(_load_toml(toml_path))

    # .env 仅作为兜底：不覆盖 TOML 已声明的字段
    for field, env_key in _TOML_ENV_KEYS.items():
        raw = dotenv.get(env_key)
        if raw not in (None, "") and field not in merged:
            merged[field] = raw

    # Nacos l3.yaml：env 未设置时覆盖 TOML/.env 默认值（优先级 env > Nacos > TOML）
    if env is None:
        merged.update(_nacos_layer_values())

    for field, env_key in _TOML_ENV_KEYS.items():
        raw = environment.get(env_key)
        if raw is not None and raw != "":
            merged[field] = raw

    # 兼容通用变量名（仅当层专属变量未设置时）：AICODING_DATABASE_URL 优先于 DATABASE_URL
    if not environment.get("AICODING_L3_DATABASE_URL"):
        generic_url = (
            environment.get("AICODING_DATABASE_URL")
            or environment.get("DATABASE_URL")
            or path_env.get("AICODING_DATABASE_URL")
            or path_env.get("DATABASE_URL")
        )
        if generic_url:
            merged["database_url"] = generic_url
    if not environment.get("AICODING_RABBITMQ_URL") and environment.get("AICODING_MQ_URL"):
        merged["mq_url"] = environment["AICODING_MQ_URL"]
    # 微服务模式：未显式给出 MQ URL 时从 Nacos common.yaml 的 aicoding.rabbitmq.url 读取
    if env is None and not merged.get("mq_url"):
        nacos_url = _nacos_config_value("aicoding.rabbitmq.url")
        if nacos_url:
            merged["mq_url"] = nacos_url

    merged.update(overrides)

    # 空字符串视为未设置，交由默认值处理
    for key in list(merged):
        if merged[key] == "" and key != "gateway_key":
            merged.pop(key)
        elif merged[key] == "":
            merged[key] = None

    try:
        return Settings(**merged)
    except ConfigError:
        raise
    except Exception as exc:  # pydantic.ValidationError
        raise ConfigError(f"配置校验失败: {exc}") from exc


def _nacos_config_value(key: str) -> str:
    """从 Nacos 配置中心读取值（未配置 AICODING_NACOS_SERVER 时返回空串；拉取失败硬失败）。"""
    import sys
    from pathlib import Path as _Path

    _root = str(_Path(__file__).resolve().parents[2])
    if _root not in sys.path:
        sys.path.insert(0, _root)
    from platform_bridge import nacos_config

    return nacos_config.get(key, "")


def create_settings(**overrides: Any) -> Settings:
    """按当前进程环境加载配置（供服务入口调用）。"""
    return load_settings(**overrides)
