"""P1 配置模块测试：默认值、环境变量覆盖、TOML 加载与非法配置校验。"""

from __future__ import annotations

from pathlib import Path

import pytest

from workflow_engine.config import ConfigError, load_settings


def test_defaults_when_env_empty() -> None:
    """空环境下全部取内置默认值。"""
    settings = load_settings(env={})
    assert settings.host == "127.0.0.1"
    assert settings.port == 8300
    assert settings.database_url.startswith("postgresql://")
    assert settings.db_schema == "l3"
    assert settings.gateway_url == "http://127.0.0.1:8100/v1"
    assert settings.agent_url == "http://127.0.0.1:8200"
    assert settings.trace_dir == "./traces"
    assert settings.is_postgres


def test_env_override() -> None:
    """环境变量覆盖默认值并做 URL 归一化。"""
    settings = load_settings(
        env={
            "AICODING_WORKFLOW_HOST": "0.0.0.0",
            "AICODING_WORKFLOW_PORT": "9300",
            "AICODING_L3_DATABASE_URL": "postgresql://user:pass@localhost:5432/wf",
            "AICODING_GATEWAY_URL": "http://10.0.0.1:8100/v1/",
            "AICODING_AGENT_URL": "http://10.0.0.2:8200",
            "AICODING_TRACE_DIR": "/tmp/traces",
            "AICODING_GATEWAY_KEY": "secret-key",
        }
    )
    assert settings.host == "0.0.0.0"
    assert settings.port == 9300
    assert settings.is_postgres
    assert settings.gateway_url == "http://10.0.0.1:8100/v1"
    assert settings.agent_url == "http://10.0.0.2:8200"
    assert settings.trace_dir == "/tmp/traces"
    assert settings.gateway_key == "secret-key"


def test_invalid_port_rejected() -> None:
    """端口越界被拒绝。"""
    with pytest.raises(ConfigError):
        load_settings(env={"AICODING_WORKFLOW_PORT": "70000"})
    with pytest.raises(ConfigError):
        load_settings(env={"AICODING_WORKFLOW_PORT": "abc"})


def test_invalid_database_url_rejected() -> None:
    """数据库协议非法被拒绝。"""
    with pytest.raises(ConfigError) as exc:
        load_settings(env={"AICODING_L3_DATABASE_URL": "mysql://localhost/wf"})
    assert "不支持的数据库协议" in str(exc.value)
    with pytest.raises(ConfigError):
        load_settings(env={"AICODING_L3_DATABASE_URL": "not-a-url"})
    with pytest.raises(ConfigError):
        load_settings(env={"AICODING_L3_DATABASE_URL": "mysql://localhost/wf"})


def test_invalid_service_url_rejected() -> None:
    """服务 URL 必须以 http(s) 开头。"""
    with pytest.raises(ConfigError):
        load_settings(env={"AICODING_GATEWAY_URL": "ftp://localhost:8100/v1"})


def test_unknown_field_rejected() -> None:
    """未知配置项（通过 overrides）被 Pydantic 拒绝。"""
    with pytest.raises(ConfigError):
        load_settings(env={}, unknown_field="x")


def test_toml_config_loaded_and_env_wins(tmp_path: Path) -> None:
    """TOML 配置加载，且环境变量优先级更高。"""
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        """
[server]
host = "0.0.0.0"
port = 8301

[database]
url = "postgresql://user:pass@localhost:5432/wf"

[services]
gateway_url = "http://127.0.0.1:8100/v1"
agent_url = "http://127.0.0.1:8200"

[trace]
trace_dir = "./toml-traces"
""",
        encoding="utf-8",
    )
    settings = load_settings(
        env={"AICODING_WORKFLOW_PORT": "8399", "AICODING_CONFIG": str(config_file)}
    )
    assert settings.host == "0.0.0.0"
    assert settings.port == 8399  # env 覆盖 TOML
    assert settings.database_url == "postgresql://user:pass@localhost:5432/wf"
    assert settings.trace_dir == "./toml-traces"


def test_missing_config_file_raises(tmp_path: Path) -> None:
    """不存在的配置文件抛出 ConfigError。"""
    with pytest.raises(ConfigError):
        load_settings(env={}, config_path=tmp_path / "nope.toml")


def test_overrides_take_precedence() -> None:
    """显式 overrides 参数优先级最高。"""
    settings = load_settings(env={"AICODING_WORKFLOW_PORT": "8301"}, port=8500)
    assert settings.port == 8500


def test_dotenv_file_provides_local_fallback() -> None:
    """层根目录 .env 存在并包含数据库/RabbitMQ 默认兜底配置。"""
    from workflow_engine.config import _dotenv_values

    env_file = Path(__file__).resolve().parents[1] / ".env"
    assert env_file.is_file()
    values = _dotenv_values()
    assert values["AICODING_L3_DATABASE_URL"].startswith(("postgresql://", "postgres://"))
    assert values["AICODING_L3_DB_SCHEMA"] == "l3"
    assert values["AICODING_RABBITMQ_URL"].startswith("amqp://")
