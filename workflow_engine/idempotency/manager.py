"""幂等管理器：幂等键生成、状态管理（PENDING/COMPLETED/FAILED）与结果缓存。"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from workflow_engine.models.idempotency import IdempotencyRecord, IdempotencyStatus
from workflow_engine.store.base import ConflictError, WorkflowStore


def compute_params_digest(params: dict[str, Any]) -> str:
    """计算参数的稳定摘要（用于幂等键生成）。"""
    try:
        canonical = json.dumps(params, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:  # pragma: no cover - 极端不可序列化场景
        canonical = repr(params)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


class IdempotencyManager:
    """幂等管理器：包装 Store 的幂等记录操作并提供语义化 API。"""

    def __init__(self, store: WorkflowStore) -> None:
        self.store = store

    def make_key(
        self,
        *,
        run_id: str,
        step_id: str,
        params: dict[str, Any] | None = None,
        explicit: str | None = None,
        attempt: int = 0,
    ) -> str:
        """生成幂等键。

        规则：
            - 显式模板：`explicit` 非空时直接使用（调用方需保证其唯一性）；
            - 默认：`idem_<run_id>_<step_id>_<参数摘要>`（重试/恢复共用同一键，
              从而保证相同操作只产生一次副作用）。
        """
        if explicit:
            return explicit
        digest = compute_params_digest(params or {})
        return f"idem_{run_id}_{step_id}_{digest}"

    async def check(self, key: str) -> IdempotencyRecord | None:
        """查询幂等键当前状态。"""
        return await self.store.get_idempotency(key)

    async def acquire(
        self,
        key: str,
        *,
        run_id: str | None = None,
        step_id: str | None = None,
        expires_at: str | None = None,
    ) -> IdempotencyRecord | None:
        """抢占幂等键。

        Returns:
            `None` 表示抢占成功（调用方应执行副作用）；
            返回 `IdempotencyRecord`（COMPLETED）表示命中缓存，无需再执行。

        Raises:
            ConflictError: 键处于 PENDING（并发执行中）。
        """
        record = IdempotencyRecord(
            idempotency_key=key,
            run_id=run_id,
            step_id=step_id,
            status=IdempotencyStatus.PENDING,
            expires_at=expires_at,
        )
        return await self.store.acquire_idempotency(record)

    async def commit(self, key: str, output: dict[str, Any]) -> None:
        """标记幂等键完成并缓存输出结果。"""
        await self.store.commit_idempotency(key, output)

    async def fail(self, key: str, error: str) -> None:
        """标记幂等键失败（允许后续重试重新抢占）。"""
        await self.store.fail_idempotency(key, error)

    async def execute_once(
        self,
        key: str,
        operation: Any,
        *,
        run_id: str | None = None,
        step_id: str | None = None,
    ) -> dict[str, Any]:
        """幂等执行一个副作用操作。

        Args:
            key: 幂等键。
            operation: 异步无参可调用对象，返回 `dict` 结果。
            run_id: 归属运行实例。
            step_id: 归属步骤。

        Returns:
            操作结果（命中缓存时直接返回缓存的输出，不执行 `operation`）。

        Raises:
            ConflictError: 键正在执行中。
            Exception: 操作本身的异常（键会被标记为 FAILED 后重新抛出）。
        """
        existing = await self.acquire(key, run_id=run_id, step_id=step_id)
        if existing is not None:
            return existing.output_json
        try:
            result = await operation()
        except Exception as exc:
            await self.fail(key, str(exc))
            raise
        await self.commit(key, result)
        return result

    @staticmethod
    def is_cached(record: IdempotencyRecord | None) -> bool:
        """判断记录是否为已完成的缓存命中。"""
        return record is not None and record.status == IdempotencyStatus.COMPLETED


__all__ = ["ConflictError", "IdempotencyManager", "compute_params_digest"]
