"""幂等键持久化与响应缓存编排。"""

from __future__ import annotations

from typing import Any

import asyncpg

from workflow_engine.models.idempotency import IdempotencyRecord, IdempotencyStatus
from workflow_engine.store._codec import _dumps, _loads
from workflow_engine.store.base import ConflictError, NotFoundError


class IdempotencyStoreMixin:
    def _row_to_idem(self, row: Any) -> IdempotencyRecord:
        return IdempotencyRecord(
            idempotency_key=row["idempotency_key"],
            run_id=row["run_id"],
            step_id=row["step_id"],
            status=row["status"],
            output_json=_loads(row["cached_response"]),
            error=row["error"],
            created_at=row["created_at"],
            expires_at=row["expires_at"],
        )

    async def get_idempotency(self, key: str) -> IdempotencyRecord | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM idempotency_records WHERE idempotency_key = $1", key
            )
        return self._row_to_idem(row) if row else None

    async def acquire_idempotency(self, record: IdempotencyRecord) -> IdempotencyRecord | None:
        existing = await self.get_idempotency(record.idempotency_key)
        if existing is not None:
            if existing.status == IdempotencyStatus.COMPLETED:
                cached = await self.idem_cache.get(record.idempotency_key)
                if cached is not None:
                    existing.output_json = cached
                return existing
            if existing.status == IdempotencyStatus.PENDING:
                raise ConflictError(f"幂等键正在执行中: {record.idempotency_key}")
        async with self.pool.acquire() as conn:
            try:
                if existing is None:
                    await conn.execute(
                        """INSERT INTO idempotency_records (idempotency_key, run_id,
                           step_id, status, cached_response, error, created_at, expires_at)
                           VALUES ($1,$2,$3,$4,$5,$6,$7,$8)""",
                        record.idempotency_key, record.run_id, record.step_id,
                        record.status.value, _dumps(record.output_json), record.error,
                        record.created_at, record.expires_at,
                    )
                else:
                    await conn.execute(
                        """UPDATE idempotency_records SET status=$1, run_id=$2, step_id=$3,
                           cached_response=$4, error=NULL, created_at=$5, expires_at=$6
                           WHERE idempotency_key=$7 AND status=$8""",
                        record.status.value, record.run_id, record.step_id,
                        _dumps(record.output_json), record.created_at, record.expires_at,
                        record.idempotency_key, IdempotencyStatus.FAILED.value,
                    )
            except asyncpg.UniqueViolationError as exc:
                raise ConflictError(
                    f"幂等键并发抢占: {record.idempotency_key}"
                ) from exc
        return None

    async def commit_idempotency(self, key: str, output: dict[str, Any]) -> None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT expires_at FROM idempotency_records WHERE idempotency_key = $1", key
            )
            if row is None:
                raise NotFoundError(f"幂等键不存在: {key}")
            await conn.execute(
                """UPDATE idempotency_records SET status=$1, cached_response=$2,
                   error=NULL WHERE idempotency_key=$3""",
                IdempotencyStatus.COMPLETED.value, _dumps(output), key,
            )
        await self.idem_cache.set(key, output, row["expires_at"])

    async def fail_idempotency(self, key: str, error: str) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """UPDATE idempotency_records SET status=$1, error=$2
                   WHERE idempotency_key=$3""",
                IdempotencyStatus.FAILED.value, error, key,
            )

    # ---------- schedules ----------

