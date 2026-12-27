"""存储层包：PostgreSQL 实现（schema 由 Flyway 迁移管理）。"""

from __future__ import annotations

from workflow_engine.store.base import ConflictError, NotFoundError, StoreError, WorkflowStore
from workflow_engine.store.postgres import PostgresStore


def create_store(database_url: str, *, schema: str | None = None) -> WorkflowStore:
    """按数据库 URL 构造 `WorkflowStore`（仅支持 PostgreSQL）。"""
    if database_url.startswith(("postgresql://", "postgres://")):
        return PostgresStore.from_url(database_url, schema=schema)
    raise StoreError(f"不支持的数据库 URL: {database_url}（仅支持 PostgreSQL）")


__all__ = [
    "ConflictError",
    "NotFoundError",
    "PostgresStore",
    "StoreError",
    "WorkflowStore",
    "create_store",
]
