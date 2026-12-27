"""P2 测试：幂等管理器键生成、缓存命中与副作用隔离。"""

from __future__ import annotations

import pytest

from workflow_engine.idempotency.manager import IdempotencyManager, compute_params_digest
from workflow_engine.models.idempotency import IdempotencyStatus
from workflow_engine.store.base import ConflictError
from workflow_engine.store import PostgresStore
from tests.conftest import make_test_store


def test_params_digest_stable_and_order_insensitive() -> None:
    """参数摘要稳定且与键顺序无关。"""
    assert compute_params_digest({"a": 1, "b": 2}) == compute_params_digest({"b": 2, "a": 1})
    assert compute_params_digest({"a": 1}) != compute_params_digest({"a": 2})


def test_make_key_rule() -> None:
    """幂等键包含 run_id、step_id 与参数摘要，可显式覆盖。"""
    manager = IdempotencyManager.__new__(IdempotencyManager)
    key = manager.make_key(run_id="run_1", step_id="s1", params={"order": "A"})
    assert key.startswith("idem_run_1_s1_")
    assert manager.make_key(run_id="run_1", step_id="s1",
                            params={"order": "A"}) == key
    assert manager.make_key(run_id="run_1", step_id="s1",
                            params={"order": "B"}) != key
    assert manager.make_key(run_id="run_1", step_id="s1",
                            explicit="{{ inputs.order_id }}") == "{{ inputs.order_id }}"


@pytest.mark.asyncio
async def test_execute_once_caches_result_no_side_effect(store: PostgresStore) -> None:
    """重复调用命中缓存：操作只执行一次，无额外副作用。"""
    manager = IdempotencyManager(store)
    calls = {"count": 0}

    async def operation() -> dict:
        calls["count"] += 1
        return {"charge_id": f"ch_{calls['count']}"}

    key = manager.make_key(run_id="run_1", step_id="pay", params={"amount": 100})
    first = await manager.execute_once(key, operation, run_id="run_1", step_id="pay")
    second = await manager.execute_once(key, operation, run_id="run_1", step_id="pay")
    third = await manager.execute_once(key, operation, run_id="run_1", step_id="pay")

    assert calls["count"] == 1
    assert first == second == third == {"charge_id": "ch_1"}

    record = await manager.check(key)
    assert record is not None and record.status == IdempotencyStatus.COMPLETED


@pytest.mark.asyncio
async def test_pending_key_conflict(store: PostgresStore) -> None:
    """键处于 PENDING 时并发抢占抛 ConflictError。"""
    manager = IdempotencyManager(store)
    key = manager.make_key(run_id="run_1", step_id="s1", params={"x": 1})
    assert await manager.acquire(key, run_id="run_1", step_id="s1") is None
    with pytest.raises(ConflictError):
        await manager.acquire(key, run_id="run_1", step_id="s1")


@pytest.mark.asyncio
async def test_failed_operation_marks_key_failed_and_allows_retry(store: PostgresStore) -> None:
    """操作失败标记 FAILED，重试时可重新抢占并成功。"""
    manager = IdempotencyManager(store)
    state = {"fail": True, "count": 0}

    async def operation() -> dict:
        state["count"] += 1
        if state["fail"]:
            raise RuntimeError("下游服务超时")
        return {"ok": True}

    key = manager.make_key(run_id="run_1", step_id="s1", params={"x": 2})
    with pytest.raises(RuntimeError):
        await manager.execute_once(key, operation, run_id="run_1", step_id="s1")

    record = await manager.check(key)
    assert record is not None and record.status == IdempotencyStatus.FAILED
    assert "超时" in (record.error or "")

    state["fail"] = False
    result = await manager.execute_once(key, operation, run_id="run_1", step_id="s1")
    assert result == {"ok": True}
    assert state["count"] == 2
    assert IdempotencyManager.is_cached(await manager.check(key)) is True


@pytest.mark.asyncio
async def test_different_params_do_not_share_cache(store: PostgresStore) -> None:
    """不同参数生成不同幂等键，各自执行一次。"""
    manager = IdempotencyManager(store)
    calls: list[str] = []

    async def make_operation(tag: str):
        async def operation() -> dict:
            calls.append(tag)
            return {"tag": tag}
        return operation

    key_a = manager.make_key(run_id="run_1", step_id="s1", params={"tag": "a"})
    key_b = manager.make_key(run_id="run_1", step_id="s1", params={"tag": "b"})
    assert await manager.execute_once(key_a, await make_operation("a")) == {"tag": "a"}
    assert await manager.execute_once(key_b, await make_operation("b")) == {"tag": "b"}
    assert calls == ["a", "b"]


@pytest.mark.asyncio
async def test_cached_result_survives_new_manager_instance(store: PostgresStore) -> None:
    """缓存落库：新建管理器实例（模拟进程重启）仍能命中缓存。"""
    manager = IdempotencyManager(store)
    calls = {"count": 0}

    async def operation() -> dict:
        calls["count"] += 1
        return {"value": "cached"}

    key = "idem_run_9_step_9_deadbeef0001"
    await manager.execute_once(key, operation)
    assert calls["count"] == 1

    fresh_manager = IdempotencyManager(store)
    result = await fresh_manager.execute_once(key, operation)
    assert result == {"value": "cached"}
    assert calls["count"] == 1
