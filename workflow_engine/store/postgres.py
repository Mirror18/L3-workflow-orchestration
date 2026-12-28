"""PostgreSQL 存储实现（基于 asyncpg）：生产级 Durable 强一致持久化。"""

from __future__ import annotations

import json
import os
from typing import Any

import asyncpg

from workflow_engine.models.approval import ApprovalRequest
from workflow_engine.models.common import utc_now_iso
from workflow_engine.models.execution import StepRun, WorkflowRun
from workflow_engine.models.idempotency import IdempotencyRecord, IdempotencyStatus
from workflow_engine.models.schedule import ScheduleRecord
from workflow_engine.models.workflow import WorkflowRecord
from workflow_engine.store.base import ConflictError, NotFoundError, WorkflowStore
from workflow_engine.store.relational import decode_dict, decode_value, encode_dict, encode_value

_IDEM_CACHE_PREFIX = "aicoding:l3:idem:"


def _dumps(value: Any) -> str:
    """JSON 文本编码（仅用于 cached_response / target_workflow_args 等文本列）。"""
    return json.dumps(value if value is not None else {}, ensure_ascii=False)


def _loads(value: Any) -> Any:
    """JSON 文本解码（兼容已是 dict/list 的情况）。"""
    if value is None:
        return {}
    if isinstance(value, (dict, list)):
        return value
    if value == "":
        return {}
    return json.loads(value)


def _decode_io(io: Any) -> Any:
    """节点参数键值行解码。"""
    from workflow_engine.store.relational import decode_value

    return decode_value(io["item_type"], io["item_value"])


def _maybe_json(raw: Any) -> Any:
    """元数据文本尽量按 JSON 解码（失败则原样返回字符串）。"""
    if raw is None:
        return None
    if isinstance(raw, (dict, list, int, float, bool)):
        return raw
    text = str(raw)
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return text


class PostgresStore(WorkflowStore):
    """PostgreSQL 持久化实现（asyncpg 连接池）。"""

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
        self._redis: Any | None = None
        self._redis_checked = False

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
        if self._redis is not None:
            try:
                await self._redis.aclose()
            except Exception:  # noqa: BLE001 - 关闭失败不影响主流程
                pass
            self._redis = None

    # ---------- Redis 幂等响应缓存（PG 精简表为真相源，Redis 仅加速） ----------

    async def _idem_cache(self) -> Any | None:
        """惰性初始化 Redis 客户端；未配置/不可用返回 None（调用方走 PG，只告警）。

        URL 取值优先级：环境变量 AICODING_REDIS_URL > Nacos common.yaml `aicoding.redis.url`。
        """
        if self._redis_checked:
            return self._redis
        self._redis_checked = True
        url = os.environ.get("AICODING_REDIS_URL") or ""
        if not url:
            try:
                import sys
                from pathlib import Path as _Path

                _root = str(_Path(__file__).resolve().parents[3])
                if _root not in sys.path:
                    sys.path.insert(0, _root)
                from platform_bridge import nacos_config

                url = nacos_config.get("aicoding.redis.url", "")
            except Exception as exc:  # noqa: BLE001 - 显式降级
                import logging

                logging.getLogger(__name__).warning(
                    "event=degrade component=l3_idem_cache reason=redis_config_unavailable "
                    "fallback=pg_record error=%s", str(exc)[:200],
                )
                url = ""
        if not url:
            return None
        try:
            import redis.asyncio as aioredis

            self._redis = aioredis.from_url(url, decode_responses=True)
            await self._redis.ping()
        except Exception as exc:  # noqa: BLE001 - 显式降级：只告警，不中断
            import logging

            logging.getLogger(__name__).warning(
                "event=degrade component=l3_idem_cache reason=redis_unavailable "
                "fallback=pg_record error=%s", str(exc)[:200],
            )
            self._redis = None
        return self._redis

    async def _cache_get(self, key: str) -> dict[str, Any] | None:
        client = await self._idem_cache()
        if client is None:
            return None
        try:
            raw = await client.get(_IDEM_CACHE_PREFIX + key)
            if raw:
                return json.loads(raw)
        except Exception as exc:  # noqa: BLE001 - 显式降级
            import logging

            logging.getLogger(__name__).warning(
                "event=degrade component=l3_idem_cache reason=redis_read_failed "
                "fallback=pg_record key=%s error=%s", key, str(exc)[:200],
            )
        return None

    async def _cache_set(self, key: str, output: dict[str, Any], expires_at: str | None) -> None:
        client = await self._idem_cache()
        if client is None:
            return
        try:
            ttl = 86400
            if expires_at:
                from datetime import datetime, timezone

                try:
                    exp = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
                    ttl = max(1, int((exp - datetime.now(timezone.utc)).total_seconds()))
                except ValueError:
                    pass
            await client.set(_IDEM_CACHE_PREFIX + key, json.dumps(output, ensure_ascii=False), ex=ttl)
        except Exception as exc:  # noqa: BLE001 - 显式降级
            import logging

            logging.getLogger(__name__).warning(
                "event=degrade component=l3_idem_cache reason=redis_write_failed "
                "fallback=pg_record key=%s error=%s", key, str(exc)[:200],
            )

    @property
    def pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError("存储未初始化，请先 await store.initialize()")
        return self._pool

    # ---------- workflows ----------

    async def save_workflow(self, record: WorkflowRecord) -> WorkflowRecord:
        spec = record.spec_json or {}
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """INSERT INTO workflows
                       (id, name, version, description, start_step, created_at, updated_at)
                       VALUES ($1,$2,$3,$4,$5,$6,$7)
                       ON CONFLICT (id) DO UPDATE SET name=EXCLUDED.name,
                            version=EXCLUDED.version, description=EXCLUDED.description,
                            start_step=EXCLUDED.start_step, updated_at=EXCLUDED.updated_at""",
                    record.id, record.name, record.version,
                    spec.get("description"), spec.get("start_step"),
                    record.created_at, record.updated_at,
                )
                await self._write_workflow_graph(conn, record.id, spec)
        return record

    async def _write_workflow_graph(self, conn: Any, workflow_id: str, spec: dict[str, Any]) -> None:
        """把工作流 DSL 写入关系表：nodes / node_io / branches / edges / metadata。"""
        await conn.execute("DELETE FROM workflow_nodes WHERE workflow_id = $1", workflow_id)
        await conn.execute("DELETE FROM workflow_node_branches WHERE workflow_id = $1", workflow_id)
        await conn.execute("DELETE FROM workflow_edges WHERE workflow_id = $1", workflow_id)
        await conn.execute("DELETE FROM workflow_metadata WHERE workflow_id = $1", workflow_id)

        steps = spec.get("steps") or []
        edge_seq = 0
        branch_seq = 0
        for order, step in enumerate(steps):
            node_id = str(step.get("id") or f"step_{order}")
            params = step.get("params") or {}
            retry = step.get("retry") or {}
            await conn.execute(
                """INSERT INTO workflow_nodes
                   (node_id, workflow_id, node_name, node_type, model_name, prompt_template,
                    action_target, timeout_seconds, max_retries, description, step_order,
                    next_step, reject_target, expression, retry_backoff,
                    retry_backoff_seconds, retry_max_backoff_seconds, idempotency_key)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18)""",
                node_id, workflow_id, str(step.get("name") or node_id),
                str(step.get("type") or "llm"),
                params.get("model"), params.get("prompt"),
                params.get("target") or params.get("url"),
                float(step.get("timeout_seconds") or 60.0),
                int(retry.get("max_retries") or 0),
                step.get("description"), order,
                step.get("next"), step.get("reject_target"), step.get("expression"),
                str(retry.get("backoff") or "fixed"),
                float(retry.get("backoff_seconds") or 1.0),
                float(retry.get("max_backoff_seconds") or 30.0),
                step.get("idempotency_key"),
            )
            for key, vtype, encoded in encode_dict(params):
                await conn.execute(
                    """INSERT INTO workflow_node_io
                       (workflow_id, node_id, direction, item_key, item_type, item_value)
                       VALUES ($1,$2,'params',$3,$4,$5)
                       ON CONFLICT (workflow_id, node_id, direction, item_key) DO UPDATE
                            SET item_type=EXCLUDED.item_type, item_value=EXCLUDED.item_value""",
                    workflow_id, node_id, key, vtype, encoded,
                )
            for key, vtype, encoded in encode_dict(step.get("input") or {}):
                await conn.execute(
                    """INSERT INTO workflow_node_io
                       (workflow_id, node_id, direction, item_key, item_type, item_value)
                       VALUES ($1,$2,'input',$3,$4,$5)
                       ON CONFLICT (workflow_id, node_id, direction, item_key) DO UPDATE
                            SET item_type=EXCLUDED.item_type, item_value=EXCLUDED.item_value""",
                    workflow_id, node_id, key, vtype, encoded,
                )
            # 分支（parallel）
            for b_order, branch in enumerate(step.get("branches") or []):
                branch_id = f"{node_id}::{branch.get('id') or b_order}"
                await conn.execute(
                    """INSERT INTO workflow_node_branches
                       (branch_id, workflow_id, node_id, branch_order, branch_name)
                       VALUES ($1,$2,$3,$4,$5)""",
                    branch_id, workflow_id, node_id, branch_seq,
                    str(branch.get("id") or f"b{b_order}"),
                )
                branch_seq += 1
                branch_steps = branch.get("steps") or []
                for b_step_order, b_step in enumerate(branch_steps):
                    b_node_id = str(b_step.get("id") or f"{branch_id}_s{b_step_order}")
                    await conn.execute(
                        """INSERT INTO workflow_nodes
                           (node_id, workflow_id, node_name, node_type, description,
                            timeout_seconds, max_retries, step_order, branch_id, branch_order)
                           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)""",
                        b_node_id, workflow_id, str(b_step.get("name") or b_node_id),
                        str(b_step.get("type") or "llm"), b_step.get("description"),
                        float(b_step.get("timeout_seconds") or 60.0),
                        int((b_step.get("retry") or {}).get("max_retries") or 0),
                        b_step_order, branch_id, b_order,
                    )
                    for key, vtype, encoded in encode_dict(b_step.get("params") or {}):
                        await conn.execute(
                            """INSERT INTO workflow_node_io
                               (workflow_id, node_id, direction, item_key, item_type, item_value)
                               VALUES ($1,$2,'params',$3,$4,$5)
                               ON CONFLICT (workflow_id, node_id, direction, item_key) DO UPDATE
                                    SET item_type=EXCLUDED.item_type,
                                        item_value=EXCLUDED.item_value""",
                            workflow_id, b_node_id, key, vtype, encoded,
                        )
            # 边（next / reject_target）
            for target in (step.get("next"), step.get("reject_target")):
                if target:
                    edge_seq += 1
                    await conn.execute(
                        """INSERT INTO workflow_edges
                           (edge_id, workflow_id, source_node_id, target_node_id, condition_expr)
                           VALUES ($1,$2,$3,$4,$5)""",
                        f"{workflow_id}::e{edge_seq}", workflow_id, node_id, str(target),
                        None if target == step.get("next") else "reject",
                    )
        for key, vtype, encoded in encode_dict(spec.get("metadata") or {}):
            await conn.execute(
                """INSERT INTO workflow_metadata (workflow_id, meta_key, meta_value)
                   VALUES ($1,$2,$3)""",
                workflow_id, key, encoded,
            )

    async def _load_workflow_spec(self, conn: Any, row: Any) -> dict[str, Any]:
        """由关系表重建工作流 DSL 边界视图（与 WorkflowSpec 结构一致）。"""
        workflow_id = row["id"]
        node_rows = await conn.fetch(
            "SELECT * FROM workflow_nodes WHERE workflow_id = $1 ORDER BY step_order",
            workflow_id,
        )
        io_rows = await conn.fetch(
            """SELECT n.node_id, io.direction, io.item_key, io.item_type, io.item_value
               FROM workflow_node_io io
               JOIN workflow_nodes n ON n.node_id = io.node_id AND n.workflow_id = io.workflow_id
               WHERE n.workflow_id = $1""",
            workflow_id,
        )
        branch_rows = await conn.fetch(
            "SELECT * FROM workflow_node_branches WHERE workflow_id = $1 ORDER BY branch_order",
            workflow_id,
        )
        meta_rows = await conn.fetch(
            "SELECT * FROM workflow_metadata WHERE workflow_id = $1", workflow_id
        )
        params_by_node: dict[str, dict[str, Any]] = {}
        input_by_node: dict[str, dict[str, Any]] = {}
        for io in io_rows:
            target = params_by_node if io["direction"] == "params" else input_by_node
            target.setdefault(io["node_id"], {})[io["item_key"]] = _decode_io(io)
        branches_by_node: dict[str, list[dict[str, Any]]] = {}
        branch_index: dict[str, dict[str, Any]] = {}
        for br in branch_rows:
            entry = {"id": br["branch_name"], "steps": []}
            branches_by_node.setdefault(br["node_id"], []).append(entry)
            branch_index[br["branch_id"]] = entry
        steps: list[dict[str, Any]] = []
        for node in node_rows:
            if node["branch_id"]:
                entry = branch_index.get(node["branch_id"])
                if entry is not None:
                    entry["steps"].append(self._node_to_step(node, params_by_node, input_by_node))
                continue
            step = self._node_to_step(node, params_by_node, input_by_node)
            if branches_by_node.get(node["node_id"]):
                step["branches"] = branches_by_node[node["node_id"]]
            steps.append(step)
        spec: dict[str, Any] = {
            "id": workflow_id,
            "name": row["name"],
            "version": row["version"],
            "steps": steps,
        }
        if row["description"] is not None:
            spec["description"] = row["description"]
        if row["start_step"] is not None:
            spec["start_step"] = row["start_step"]
        if meta_rows:
            spec["metadata"] = {m["meta_key"]: _maybe_json(m["meta_value"]) for m in meta_rows}
        return spec

    @staticmethod
    def _node_to_step(
        node: Any,
        params_by_node: dict[str, dict[str, Any]],
        input_by_node: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        step: dict[str, Any] = {
            "id": node["node_id"],
            "type": node["node_type"],
            "name": node["node_name"],
        }
        if node["description"] is not None:
            step["description"] = node["description"]
        params = dict(params_by_node.get(node["node_id"], {}))
        if params:
            step["params"] = params
        inputs = dict(input_by_node.get(node["node_id"], {}))
        if inputs:
            step["input"] = inputs
        if node["next_step"]:
            step["next"] = node["next_step"]
        if node["reject_target"]:
            step["reject_target"] = node["reject_target"]
        if node["expression"]:
            step["expression"] = node["expression"]
        if node["idempotency_key"]:
            step["idempotency_key"] = node["idempotency_key"]
        if node["timeout_seconds"] is not None:
            step["timeout_seconds"] = node["timeout_seconds"]
        step["retry"] = {
            "max_retries": node["max_retries"],
            "backoff": node["retry_backoff"],
            "backoff_seconds": node["retry_backoff_seconds"],
            "max_backoff_seconds": node["retry_max_backoff_seconds"],
        }
        return step

    async def get_workflow(self, workflow_id: str) -> WorkflowRecord | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM workflows WHERE id = $1", workflow_id)
            if row is None:
                return None
            spec = await self._load_workflow_spec(conn, row)
        return WorkflowRecord(
            id=row["id"],
            name=row["name"],
            version=row["version"],
            spec_json=spec,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    async def list_workflows(self) -> list[WorkflowRecord]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("SELECT * FROM workflows ORDER BY created_at")
            out: list[WorkflowRecord] = []
            for row in rows:
                spec = await self._load_workflow_spec(conn, row)
                out.append(
                    WorkflowRecord(
                        id=row["id"],
                        name=row["name"],
                        version=row["version"],
                        spec_json=spec,
                        created_at=row["created_at"],
                        updated_at=row["updated_at"],
                    )
                )
        return out

    # ---------- workflow_runs ----------

    async def _load_run_context(self, conn: Any, run_id: str) -> dict[str, Any]:
        """由 workflow_run_variables 键值表重建运行上下文视图（支持嵌套 JSON）。"""
        rows = await conn.fetch(
            "SELECT var_key, var_type, var_value FROM workflow_run_variables WHERE run_id = $1",
            run_id,
        )
        merged: dict[str, Any] = {}
        for row in rows:
            merged[row["var_key"]] = decode_value(row["var_type"], row["var_value"])
        return merged

    async def _save_run_context(self, conn: Any, run_id: str, context: dict[str, Any]) -> None:
        """把运行上下文写入 workflow_run_variables（先清后插，强类型键值）。"""
        await conn.execute("DELETE FROM workflow_run_variables WHERE run_id = $1", run_id)
        for key, value in (context or {}).items():
            vtype, encoded = encode_value(value)
            await conn.execute(
                """INSERT INTO workflow_run_variables
                   (run_id, var_key, var_type, var_value, updated_at)
                   VALUES ($1,$2,$3,$4, NOW())
                   ON CONFLICT (run_id, var_key) DO UPDATE
                        SET var_type=EXCLUDED.var_type, var_value=EXCLUDED.var_value,
                            updated_at=NOW()""",
                run_id, str(key), vtype, encoded,
            )

    async def _row_to_run(self, conn: Any, row: Any) -> WorkflowRun:
        context = await self._load_run_context(conn, row["run_id"])
        spec_snapshot = None
        if row["workflow_id"]:
            wf_row = await conn.fetchrow(
                "SELECT * FROM workflows WHERE id = $1", row["workflow_id"]
            )
            if wf_row is not None:
                spec_snapshot = await self._load_workflow_spec(conn, wf_row)
        return WorkflowRun(
            run_id=row["run_id"],
            workflow_id=row["workflow_id"],
            workflow_name=row["workflow_name"],
            status=row["status"],
            context=context,
            current_step=row["current_step"],
            error=row["error"],
            trace_id=row["trace_id"],
            spec_json=spec_snapshot,
            created_at=row["created_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )

    async def create_run(self, run: WorkflowRun) -> WorkflowRun:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """INSERT INTO workflow_runs (run_id, workflow_id, workflow_name, status,
                       current_step, error, trace_id, created_at, started_at, finished_at)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)""",
                    run.run_id, run.workflow_id, run.workflow_name, run.status.value,
                    run.current_step, run.error, run.trace_id,
                    run.created_at, run.started_at, run.finished_at,
                )
                await self._save_run_context(conn, run.run_id, run.context)
        return run

    async def get_run(self, run_id: str) -> WorkflowRun | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM workflow_runs WHERE run_id = $1", run_id)
            return await self._row_to_run(conn, row) if row else None

    async def list_runs(self, status: str | None = None,
                        workflow_id: str | None = None) -> list[WorkflowRun]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            params.append(status)
            clauses.append(f"status = ${len(params)}")
        if workflow_id:
            params.append(workflow_id)
            clauses.append(f"workflow_id = ${len(params)}")
        sql = "SELECT * FROM workflow_runs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at"
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(sql, *params)
            return [await self._row_to_run(conn, row) for row in rows]

    async def update_run(self, run: WorkflowRun) -> WorkflowRun:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """UPDATE workflow_runs SET status=$1, current_step=$2, error=$3,
                       started_at=$4, finished_at=$5 WHERE run_id=$6""",
                    run.status.value, run.current_step, run.error,
                    run.started_at, run.finished_at, run.run_id,
                )
                await self._save_run_context(conn, run.run_id, run.context)
        return run

    async def update_run_status(self, run_id: str, status: str, *,
                                error: str | None = None,
                                context: dict[str, Any] | None = None,
                                current_step: str | None = None,
                                finished_at: str | None = None,
                                started_at: str | None = None) -> None:
        assignments: list[str] = ["status = $1"]
        params: list[Any] = [status]
        if error is not None:
            params.append(error)
            assignments.append(f"error = ${len(params)}")
        if current_step is not None:
            params.append(current_step)
            assignments.append(f"current_step = ${len(params)}")
        if finished_at is not None:
            params.append(finished_at)
            assignments.append(f"finished_at = ${len(params)}")
        if started_at is not None:
            params.append(started_at)
            assignments.append(f"started_at = ${len(params)}")
        params.append(run_id)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                result = await conn.execute(
                    f"UPDATE workflow_runs SET {', '.join(assignments)} "
                    f"WHERE run_id = ${len(params)}",
                    *params,
                )
                if result.endswith("0"):
                    raise NotFoundError(f"运行实例不存在: {run_id}")
                if context is not None:
                    await self._save_run_context(conn, run_id, context)

    # ---------- step_runs ----------

    def _row_to_step(self, row: Any) -> StepRun:
        return StepRun(
            step_run_id=row["step_run_id"],
            run_id=row["run_id"],
            step_id=row["step_id"],
            step_type=row["step_type"],
            status=row["status"],
            attempt=row["attempt"],
            input_json=_loads(row["input_summary"]),
            output_json=_loads(row["output_summary"]),
            error=row["error"],
            next_step=row["next_step"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )

    async def save_step_run(self, step_run: StepRun) -> StepRun:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO step_runs (step_run_id, run_id, step_id, step_type, status,
                   attempt, input_summary, output_summary, error, next_step,
                   started_at, finished_at)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)
                   ON CONFLICT (step_run_id) DO UPDATE SET status=EXCLUDED.status,
                        attempt=EXCLUDED.attempt, input_summary=EXCLUDED.input_summary,
                        output_summary=EXCLUDED.output_summary, error=EXCLUDED.error,
                        next_step=EXCLUDED.next_step, started_at=EXCLUDED.started_at,
                        finished_at=EXCLUDED.finished_at""",
                step_run.step_run_id, step_run.run_id, step_run.step_id, step_run.step_type,
                step_run.status.value, step_run.attempt, _dumps(step_run.input_json),
                _dumps(step_run.output_json), step_run.error, step_run.next_step,
                step_run.started_at, step_run.finished_at,
            )
        return step_run

    async def get_step_run(self, step_run_id: str) -> StepRun | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM step_runs WHERE step_run_id = $1", step_run_id
            )
        return self._row_to_step(row) if row else None

    async def list_step_runs(self, run_id: str) -> list[StepRun]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM step_runs WHERE run_id = $1 ORDER BY started_at NULLS FIRST",
                run_id,
            )
        return [self._row_to_step(row) for row in rows]

    async def latest_step_run(self, run_id: str, step_id: str) -> StepRun | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT * FROM step_runs WHERE run_id = $1 AND step_id = $2
                   ORDER BY attempt DESC LIMIT 1""",
                run_id, step_id,
            )
        return self._row_to_step(row) if row else None

    async def checkpoint(self, run: WorkflowRun, step_run: StepRun | None = None) -> None:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                if step_run is not None:
                    await conn.execute(
                        """INSERT INTO step_runs (step_run_id, run_id, step_id, step_type,
                           status, attempt, input_summary, output_summary, error, next_step,
                           started_at, finished_at)
                           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)
                           ON CONFLICT (step_run_id) DO UPDATE SET status=EXCLUDED.status,
                                attempt=EXCLUDED.attempt, input_summary=EXCLUDED.input_summary,
                                output_summary=EXCLUDED.output_summary, error=EXCLUDED.error,
                                next_step=EXCLUDED.next_step, started_at=EXCLUDED.started_at,
                                finished_at=EXCLUDED.finished_at""",
                        step_run.step_run_id, step_run.run_id, step_run.step_id,
                        step_run.step_type, step_run.status.value, step_run.attempt,
                        _dumps(step_run.input_json), _dumps(step_run.output_json),
                        step_run.error, step_run.next_step, step_run.started_at,
                        step_run.finished_at,
                    )
                result = await conn.execute(
                    """UPDATE workflow_runs SET status=$1, current_step=$2, error=$3,
                       started_at=$4, finished_at=$5 WHERE run_id=$6""",
                    run.status.value, run.current_step, run.error,
                    run.started_at, run.finished_at, run.run_id,
                )
                if result.endswith("0"):
                    raise NotFoundError(f"运行实例不存在: {run.run_id}")
                await self._save_run_context(conn, run.run_id, run.context)

    # ---------- approvals ----------

    async def _row_to_approval(self, conn: Any, row: Any) -> ApprovalRequest:
        payload_rows = await conn.fetch(
            """SELECT item_key, item_type, item_value FROM approval_payload_items
               WHERE approval_id = $1""",
            row["approval_id"],
        )
        return ApprovalRequest(
            approval_id=row["approval_id"],
            run_id=row["run_id"],
            step_id=row["step_id"],
            title=row["title"],
            prompt=row["prompt"],
            payload=decode_dict(payload_rows),
            decision=row["decision"],
            comment=row["comment"],
            approver=row["approver"],
            created_at=row["created_at"],
            resolved_at=row["resolved_at"],
        )

    async def create_approval(self, request: ApprovalRequest) -> ApprovalRequest:
        payload = request.payload or {}
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """INSERT INTO approvals (approval_id, run_id, step_id, title, prompt,
                       action_code, target_resource, reason,
                       decision, comment, approver, created_at, resolved_at)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)""",
                    request.approval_id, request.run_id, request.step_id, request.title,
                    request.prompt,
                    str(payload.get("action_code") or "approve")[:64],
                    str(payload.get("target_resource") or payload.get("resource") or "")[:256] or None,
                    str(payload.get("reason") or "") or None,
                    request.decision.value if request.decision else None,
                    request.comment, request.approver, request.created_at,
                    request.resolved_at,
                )
                for key, vtype, encoded in encode_dict(payload):
                    await conn.execute(
                        """INSERT INTO approval_payload_items
                           (approval_id, item_key, item_type, item_value)
                           VALUES ($1,$2,$3,$4)""",
                        request.approval_id, key, vtype, encoded,
                    )
        return request

    async def get_approval(self, approval_id: str) -> ApprovalRequest | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM approvals WHERE approval_id = $1", approval_id
            )
            return await self._row_to_approval(conn, row) if row else None

    async def get_pending_approval(self, run_id: str,
                                   step_id: str) -> ApprovalRequest | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT * FROM approvals WHERE run_id = $1 AND step_id = $2
                   AND decision IS NULL ORDER BY created_at DESC LIMIT 1""",
                run_id, step_id,
            )
            return await self._row_to_approval(conn, row) if row else None

    async def resolve_approval(self, approval_id: str, decision: str,
                               comment: str | None = None,
                               approver: str | None = None) -> ApprovalRequest:
        record = await self.get_approval(approval_id)
        if record is None:
            raise NotFoundError(f"审批记录不存在: {approval_id}")
        if record.resolved:
            raise ConflictError(f"审批已处理: {approval_id}")
        resolved_at = utc_now_iso()
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """UPDATE approvals SET decision=$1, comment=$2, approver=$3,
                   resolved_at=$4 WHERE approval_id=$5 AND decision IS NULL""",
                decision, comment, approver, resolved_at, approval_id,
            )
        if result.endswith("0"):
            raise ConflictError(f"审批已处理: {approval_id}")
        record.decision = decision
        record.comment = comment
        record.approver = approver
        record.resolved_at = resolved_at
        return record

    async def list_approvals(self, run_id: str) -> list[ApprovalRequest]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM approvals WHERE run_id = $1 ORDER BY created_at", run_id
            )
            return [await self._row_to_approval(conn, row) for row in rows]

    # ---------- idempotency ----------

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
                cached = await self._cache_get(record.idempotency_key)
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
        await self._cache_set(key, output, row["expires_at"])

    async def fail_idempotency(self, key: str, error: str) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """UPDATE idempotency_records SET status=$1, error=$2
                   WHERE idempotency_key=$3""",
                IdempotencyStatus.FAILED.value, error, key,
            )

    # ---------- schedules ----------

    def _row_to_schedule(self, row: Any) -> ScheduleRecord:
        return ScheduleRecord(
            schedule_id=row["schedule_id"],
            workflow_id=row["workflow_id"],
            cron_expr=row["cron_expr"],
            is_active=bool(row["is_active"]),
            input_json=_loads(row["target_workflow_args"]),
            last_run_at=row["last_run_at"],
            next_run_at=row["next_run_at"],
            created_at=row["created_at"],
        )

    async def save_schedule(self, record: ScheduleRecord) -> ScheduleRecord:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO schedules (schedule_id, workflow_id, cron_expr, is_active,
                   target_workflow_args, last_run_at, next_run_at, created_at)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                   ON CONFLICT (schedule_id) DO UPDATE SET workflow_id=EXCLUDED.workflow_id,
                        cron_expr=EXCLUDED.cron_expr, is_active=EXCLUDED.is_active,
                        target_workflow_args=EXCLUDED.target_workflow_args,
                        last_run_at=EXCLUDED.last_run_at,
                        next_run_at=EXCLUDED.next_run_at""",
                record.schedule_id, record.workflow_id, record.cron_expr, record.is_active,
                _dumps(record.input_json), record.last_run_at, record.next_run_at,
                record.created_at,
            )
        return record

    async def get_schedule(self, schedule_id: str) -> ScheduleRecord | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM schedules WHERE schedule_id = $1", schedule_id
            )
        return self._row_to_schedule(row) if row else None

    async def list_schedules(self, active_only: bool = False) -> list[ScheduleRecord]:
        sql = "SELECT * FROM schedules"
        if active_only:
            sql += " WHERE is_active = TRUE"
        sql += " ORDER BY created_at"
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(sql)
        return [self._row_to_schedule(row) for row in rows]

    async def update_schedule(self, record: ScheduleRecord) -> ScheduleRecord:
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """UPDATE schedules SET cron_expr=$1, is_active=$2, last_run_at=$3,
                   next_run_at=$4 WHERE schedule_id=$5""",
                record.cron_expr, record.is_active, record.last_run_at,
                record.next_run_at, record.schedule_id,
            )
        if result.endswith("0"):
            raise NotFoundError(f"调度记录不存在: {record.schedule_id}")
        return record
