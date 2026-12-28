"""pytest 公共夹具：共享 PostgreSQL 测试 schema（l3_test）+ 临时 Trace 目录。"""
from __future__ import annotations

import asyncio
import os
os.environ.setdefault("AICODING_SSRF_ALLOWED_HOSTS", "tool.test,example.com")
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio

from workflow_engine.config import Settings, load_settings
from workflow_engine.store import PostgresStore, create_store
from workflow_engine.trace import TraceWriter

TEST_DB_URL = os.environ.get(
    "AICODING_TEST_POSTGRES_URL", "postgresql://aicoding:aicoding@127.0.0.1:55432/aicoding"
)
TEST_SCHEMA = "l3_test"
MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"

# 让 CLI/子进程默认也指向同一测试库
os.environ.setdefault("AICODING_L3_DATABASE_URL", TEST_DB_URL)
os.environ.setdefault("AICODING_L3_DB_SCHEMA", TEST_SCHEMA)
os.environ.pop("AICODING_RABBITMQ_URL", None)
os.environ.pop("AICODING_MQ_URL", None)

_TABLES = (
    "workflow_edges",
    "workflow_node_io",
    "workflow_node_branches",
    "workflow_nodes",
    "workflow_metadata",
    "workflow_run_variables",
    "workflow_runs",
    "workflows",
    "step_runs",
    "approvals",
    "approval_payload_items",
    "idempotency_records",
    "schedules",
)


async def _ensure_schema() -> None:
    dsn = TEST_DB_URL.replace("postgres://", "postgresql://", 1)
    conn = await asyncpg.connect(dsn=dsn, server_settings={"search_path": f"{TEST_SCHEMA},public"})
    try:
        await conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{TEST_SCHEMA}"')
        for table in _TABLES:
            await conn.execute(f'DROP TABLE IF EXISTS "{TEST_SCHEMA}".{table} CASCADE')
        for migration in sorted(MIGRATIONS_DIR.glob("V*__*.sql")):
            sql = migration.read_text(encoding="utf-8").replace("l3.", f"{TEST_SCHEMA}.")
            for statement in sql.split(";"):
                stmt = statement.strip()
                if stmt:
                    await conn.execute(stmt)
    finally:
        await conn.close()


async def _truncate() -> None:
    dsn = TEST_DB_URL.replace("postgres://", "postgresql://", 1)
    conn = await asyncpg.connect(dsn=dsn, server_settings={"search_path": f"{TEST_SCHEMA},public"})
    try:
        table_list = ", ".join(f'"{TEST_SCHEMA}".{t}' for t in _TABLES)
        await conn.execute(f"TRUNCATE TABLE {table_list} CASCADE")
    finally:
        await conn.close()


@pytest.fixture(scope="session", autouse=True)
def _schema_ready() -> None:
    asyncio.run(_ensure_schema())
    yield
    asyncio.run(_drop_schema())


async def _drop_schema() -> None:
    dsn = TEST_DB_URL.replace("postgres://", "postgresql://", 1)
    conn = await asyncpg.connect(dsn=dsn)
    try:
        await conn.execute(f'DROP SCHEMA IF EXISTS "{TEST_SCHEMA}" CASCADE')
    finally:
        await conn.close()


@pytest.fixture(autouse=True)
def _clean_tables(_schema_ready) -> Iterator[None]:
    asyncio.run(_truncate())
    yield
    asyncio.run(_truncate())


def make_test_store(*_args, **_kwargs) -> PostgresStore:
    """构造指向测试 schema 的 PG Store（忽略旧的文件路径参数）。"""
    return create_store(TEST_DB_URL, schema=TEST_SCHEMA)


@pytest.fixture()
def tmp_trace_dir(tmp_path: Path) -> Path:
    """临时 Trace 目录。"""
    return tmp_path / "traces"


@pytest.fixture()
def trace_writer(tmp_trace_dir: Path) -> TraceWriter:
    """指向临时目录的 TraceWriter。"""
    return TraceWriter(tmp_trace_dir)


@pytest_asyncio.fixture()
async def store() -> AsyncIterator[PostgresStore]:
    """已初始化的测试 PG Store。"""
    pg_store = make_test_store()
    await pg_store.initialize()
    yield pg_store
    await pg_store.close()


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    """测试用配置（PostgreSQL 测试 schema + 临时 Trace 目录）。"""
    return load_settings(
        env={
            "AICODING_L3_DATABASE_URL": TEST_DB_URL,
            "AICODING_L3_DB_SCHEMA": TEST_SCHEMA,
            "AICODING_TRACE_DIR": str(tmp_path / "traces"),
        }
    )

