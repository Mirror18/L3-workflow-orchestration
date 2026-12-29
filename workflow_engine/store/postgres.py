"""PostgreSQL 存储实现（asyncpg）：连接池生命周期与健康检查；领域方法由同目录 mixin 提供。"""

from __future__ import annotations

import os

import asyncpg

from workflow_engine.store.base import WorkflowStore
from workflow_engine.store.graph_store import WorkflowGraphMixin
from workflow_engine.store.idempotency_cache import IdempotencyCache
from workflow_engine.store.idempotency_store import IdempotencyStoreMixin
from workflow_engine.store.run_store import RunStoreMixin

__all__ = ["PostgresStore"]


class PostgresStore(
    IdempotencyStoreMixin,
    RunStoreMixin,
    WorkflowGraphMixin,
    WorkflowStore,
):
    """PostgreSQL 持久化实现（asyncpg 连接池；领域方法拆分在 graph/run/idempotency mixin）。"""

    def __init__(
        self,
        dsn: str,
        *,
        schema: str | None = None,
        min_size: int = 1,
        max_size: int = 10,
    ) -> None:
        self.dsn = dsn
        self.schema = schema or os.environ.get("AICODING_L3_DB_SCHEMA", "l3")
        self.min_size = min_size
        self.max_size = max_size
        self._pool: asyncpg.Pool | None = None
        self.idem_cache = IdempotencyCache()

    @classmethod
    def from_url(cls, url: str, *, schema: str | None = None) -> PostgresStore:
        """从 `postgresql://user:pass@host:port/db` 构造。"""
        dsn = url.replace("postgres://", "postgresql://", 1)
        return cls(dsn, schema=schema)

    async def initialize(self) -> None:
        if self._pool is not None:
            return
        self._pool = await asyncpg.create_pool(
            dsn=self.dsn,
            min_size=self.min_size,
            max_size=self.max_size,
            server_settings={"search_path": f"{self.schema},public"},
        )
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT to_regclass($1) AS workflows,
                          to_regclass($2) AS workflow_runs,
                          to_regclass($3) AS step_runs""",
                f"{self.schema}.workflows",
                f"{self.schema}.workflow_runs",
                f"{self.schema}.step_runs",
            )
        if not row or any(row[n] is None for n in ("workflows", "workflow_runs", "step_runs")):
            await self._pool.close()
            self._pool = None
            raise RuntimeError(
                f"schema {self.schema!r} 尚未迁移，请先执行 ./scripts/db-migrate.sh"
            )

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
        await self.idem_cache.close()

    @property
    def pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError("存储未初始化，请先 await store.initialize()")
        return self._pool
