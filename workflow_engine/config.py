"""配置加载模块：环境变量 + 可选 TOML 配置文件，Pydantic 强校验。

优先级：环境变量 > TOML 配置文件 > 内置默认值。

环境变量：
    AICODING_WORKFLOW_HOST / PORT       服务监听地址（默认 127.0.0.1:8300）
    DATABASE_URL                         postgresql://... 或 sqlite:///path.db（默认 sqlite:///./data/workflow.db）
    AICODING_GATEWAY_URL                 L1 模型网关（默认 http://127.0.0.1:8100/v1）
    AICODING_GATEWAY_KEY                 L1 鉴权 Key（可为空）
    AICODING_AGENT_URL                   L2 Agent 运行时（默认 http://127.0.0.1:8200）
    AICODING_TRACE_DIR                   Trace 目录（默认 ./traces）
    AICODING_CONFIG                      可选 TOML 配置文件路径
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8300
DEFAULT_DB_URL = "sqlite:///./data/workflow.db"
DEFAULT_GATEWAY_URL = "http://127.0.0.1:8100/v1"
DEFAULT_AGENT_URL = "http://127.0.0.1:8200"
DEFAULT_TRACE_DIR = "./traces"


class ConfigError(ValueError):
    """配置校验或加载失败。"""


class Settings(BaseModel):
    """运行时配置（强校验）。"""

    model_config = ConfigDict(extra="forbid")

    host: str = Field(default=DEFAULT_HOST, description="HTTP 服务监听地址")
    port: int = Field(default=DEFAULT_PORT, ge=1, le=65535, description="HTTP 服务端口")
    database_url: str = Field(default=DEFAULT_DB_URL, description="存储连接串")
    gateway_url: str = Field(default=DEFAULT_GATEWAY_URL, description="L1 模型网关 URL")
    gateway_key: str | None = Field(default=None, description="L1 鉴权 Key")
    default_model: str = Field(default="gpt-4o-mini", description="LLM 步骤默认模型名")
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

    @field_validator("database_url")
    @classmethod
    def _check_database_url(cls, value: str) -> str:
        if not value or "://" not in value:
            raise ConfigError(
                f"database_url 非法: {value!r}，仅支持 sqlite:///... 或 postgresql://..."
            )
        scheme = value.split("://", 1)[0]
        if scheme not in {"sqlite", "postgresql", "postgres"}:
            raise ConfigError(f"不支持的数据库协议: {scheme}（仅 sqlite / postgresql）")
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

    @property
    def is_sqlite(self) -> bool:
        """当前配置是否指向 SQLite。"""
        return self.database_url.startswith("sqlite://")


_TOML_ENV_KEYS = {
    "host": "AICODING_WORKFLOW_HOST",
    "port": "AICODING_WORKFLOW_PORT",
    "database_url": "DATABASE_URL",
    "gateway_url": "AICODING_GATEWAY_URL",
    "gateway_key": "AICODING_GATEWAY_KEY",
    "default_model": "AICODING_DEFAULT_MODEL",
    "agent_url": "AICODING_AGENT_URL",
    "trace_dir": "AICODING_TRACE_DIR",
    "request_timeout_seconds": "AICODING_REQUEST_TIMEOUT_SECONDS",
    "http_timeout_seconds": "AICODING_HTTP_TIMEOUT_SECONDS",
    "default_retry_backoff_seconds": "AICODING_RETRY_BACKOFF_SECONDS",
    "max_steps_per_run": "AICODING_MAX_STEPS_PER_RUN",
}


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
    environment = dict(os.environ if env is None else env)
    merged: dict[str, Any] = {}

    toml_path = config_path or environment.get("AICODING_CONFIG")
    if toml_path:
        merged.update(_load_toml(toml_path))

    for field, env_key in _TOML_ENV_KEYS.items():
        raw = environment.get(env_key)
        if raw is not None and raw != "":
            merged[field] = raw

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


def create_settings(**overrides: Any) -> Settings:
    """按当前进程环境加载配置（供服务入口调用）。"""
    return load_settings(**overrides)
