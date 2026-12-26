"""pytest 公共夹具：提供隔离的 SQLite Store、临时 Trace 目录与测试配置。"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio

from workflow_engine.config import Settings, load_settings
from workflow_engine.store.sqlite import SQLiteStore
from workflow_engine.trace import TraceWriter


@pytest.fixture()
def tmp_trace_dir(tmp_path: Path) -> Path:
    """临时 Trace 目录。"""
    return tmp_path / "traces"


@pytest.fixture()
def trace_writer(tmp_trace_dir: Path) -> TraceWriter:
    """指向临时目录的 TraceWriter。"""
    return TraceWriter(tmp_trace_dir)


@pytest.fixture()
def sqlite_store(tmp_path: Path) -> SQLiteStore:
    """未初始化的文件型 SQLite Store（每个测试独立库文件）。"""
    db_path = tmp_path / "test.db"
    return SQLiteStore(str(db_path))


@pytest_asyncio.fixture()
async def store(sqlite_store: SQLiteStore) -> AsyncIterator[SQLiteStore]:
    """已初始化的 SQLite Store，测试结束自动关闭。"""
    await sqlite_store.initialize()
    yield sqlite_store
    await sqlite_store.close()


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    """测试用配置（SQLite 文件库 + 临时 Trace 目录）。"""
    return load_settings(
        env={
            "DATABASE_URL": f"sqlite:///{tmp_path / 'wf.db'}",
            "AICODING_TRACE_DIR": str(tmp_path / "traces"),
        }
    )


def env_flag(name: str) -> bool:
    """读取布尔型环境变量标志（用于开启可选 PostgreSQL 测试）。"""
    return os.environ.get(name, "").lower() in {"1", "true", "yes", "on"}
