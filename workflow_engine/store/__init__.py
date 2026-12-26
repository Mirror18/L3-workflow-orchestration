"""存储层包：统一工厂函数按配置返回 SQLite / PostgreSQL 实现。"""

from __future__ import annotations

from workflow_engine.store.base import ConflictError, NotFoundError, StoreError, WorkflowStore
from workflow_engine.store.postgres import PostgresStore
from workflow_engine.store.sqlite import SQLiteStore


def create_store(database_url: str) -> WorkflowStore:
    """按数据库 URL 构造对应的 `WorkflowStore` 实现。

    Args:
        database_url: `sqlite:///./data/workflow.db` 或 `postgresql://user:pass@host/db`。

    Returns:
        未初始化的 Store 实例（调用方需 `await store.initialize()`）。
    """
    if database_url.startswith("sqlite://"):
        return SQLiteStore.from_url(database_url)
    if database_url.startswith(("postgresql://", "postgres://")):
        return PostgresStore.from_url(database_url)
    raise StoreError(f"不支持的数据库 URL: {database_url}")


__all__ = [
    "ConflictError",
    "NotFoundError",
    "PostgresStore",
    "SQLiteStore",
    "StoreError",
    "WorkflowStore",
    "create_store",
]
