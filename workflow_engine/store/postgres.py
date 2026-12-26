"""PostgreSQL 存储实现（基于 asyncpg）：生产级 Durable 强一致持久化。"""

from __future__ import annotations

import json
from typing import Any

import asyncpg

from workflow_engine.models.approval import ApprovalRequest
from workflow_engine.models.common import utc_now_iso
from workflow_engine.models.execution import StepRun, WorkflowRun
from workflow_engine.models.idempotency import IdempotencyRecord, IdempotencyStatus
from workflow_engine.models.schedule import ScheduleRecord
from workflow_engine.models.workflow import WorkflowRecord
from workflow_engine.store.base import ConflictError, NotFoundError, WorkflowStore

SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS workflows (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        version TEXT NOT NULL,
        spec_json JSONB NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_runs (
        run_id TEXT PRIMARY KEY,
        workflow_id TEXT NOT NULL,
        workflow_name TEXT,
        status TEXT NOT NULL,
        context_json JSONB NOT NULL DEFAULT '{}'::jsonb,
        current_step TEXT,
        error TEXT,
        trace_id TEXT NOT NULL,
        spec_json JSONB,
        created_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS step_runs (
        step_run_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        step_id TEXT NOT NULL,
        step_type TEXT NOT NULL,
        status TEXT NOT NULL,
        attempt INTEGER NOT NULL DEFAULT 0,
        input_json JSONB NOT NULL DEFAULT '{}'::jsonb,
        output_json JSONB NOT NULL DEFAULT '{}'::jsonb,
        error TEXT,
        next_step TEXT,
        started_at TEXT,
        finished_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_step_runs_run ON step_runs(run_id)",
    """
    CREATE TABLE IF NOT EXISTS approvals (
        approval_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        step_id TEXT NOT NULL,
        title TEXT,
        prompt TEXT,
        payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
        decision TEXT,
        comment TEXT,
        approver TEXT,
        created_at TEXT NOT NULL,
        resolved_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS idempotency_records (
        idempotency_key TEXT PRIMARY KEY,
        run_id TEXT,
        step_id TEXT,
        status TEXT NOT NULL,
        output_json JSONB NOT NULL DEFAULT '{}'::jsonb,
        error TEXT,
        created_at TEXT NOT NULL,
        expires_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS schedules (
        schedule_id TEXT PRIMARY KEY,
        workflow_id TEXT NOT NULL,
        cron_expr TEXT NOT NULL,
        is_active BOOLEAN NOT NULL DEFAULT TRUE,
        input_json JSONB NOT NULL DEFAULT '{}'::jsonb,
        last_run_at TEXT,
        next_run_at TEXT,
        created_at TEXT NOT NULL
    )
    """,
)


def _dumps(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False)


def _loads(value: Any) -> Any:
    """asyncpg 返回 JSONB 为字符串（未注册 codec 时），兼容 dict 直返。"""
    if value is None:
        return {}
    if isinstance(value, (dict, list)):
        return value
    if value == "":
        return {}
    return json.loads(value)


class PostgresStore(WorkflowStore):
    """PostgreSQL 持久化实现（asyncpg 连接池）。"""

    def __init__(self, dsn: str, *, min_size: int = 1, max_size: int = 10) -> None:
        self.dsn = dsn
        self.min_size = min_size
        self.max_size = max_size
        self._pool: asyncpg.Pool | None = None

    @classmethod
    def from_url(cls, url: str) -> PostgresStore:
        """从 `postgresql://user:pass@host:port/db` 构造。"""
        dsn = url.replace("postgres://", "postgresql://", 1)
        return cls(dsn)

    async def initialize(self) -> None:
        if self._pool is not None:
            return
        self._pool = await asyncpg.create_pool(
            dsn=self.dsn, min_size=self.min_size, max_size=self.max_size
        )
        async with self._pool.acquire() as conn:
            for statement in SCHEMA_STATEMENTS:
                await conn.execute(statement)

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    @property
    def pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError("存储未初始化，请先 await store.initialize()")
        return self._pool

    # ---------- workflows ----------

    async def save_workflow(self, record: WorkflowRecord) -> WorkflowRecord:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO workflows (id, name, version, spec_json, created_at, updated_at)
                   VALUES ($1,$2,$3,$4::jsonb,$5,$6)
                   ON CONFLICT (id) DO UPDATE SET name=EXCLUDED.name,
                        version=EXCLUDED.version, spec_json=EXCLUDED.spec_json,
                        updated_at=EXCLUDED.updated_at""",
                record.id, record.name, record.version, _dumps(record.spec_json),
                record.created_at, record.updated_at,
            )
        return record

    async def get_workflow(self, workflow_id: str) -> WorkflowRecord | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM workflows WHERE id = $1", workflow_id)
        if row is None:
            return None
        return WorkflowRecord(
            id=row["id"],
            name=row["name"],
            version=row["version"],
            spec_json=_loads(row["spec_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    async def list_workflows(self) -> list[WorkflowRecord]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("SELECT * FROM workflows ORDER BY created_at")
        return [
            WorkflowRecord(
                id=row["id"],
                name=row["name"],
                version=row["version"],
                spec_json=_loads(row["spec_json"]),
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
            for row in rows
        ]

    # ---------- workflow_runs ----------

    def _row_to_run(self, row: Any) -> WorkflowRun:
        return WorkflowRun(
            run_id=row["run_id"],
            workflow_id=row["workflow_id"],
            workflow_name=row["workflow_name"],
            status=row["status"],
            context=_loads(row["context_json"]),
            current_step=row["current_step"],
            error=row["error"],
            trace_id=row["trace_id"],
            spec_json=_loads(row["spec_json"]) if row["spec_json"] else None,
            created_at=row["created_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )

    async def create_run(self, run: WorkflowRun) -> WorkflowRun:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO workflow_runs (run_id, workflow_id, workflow_name, status,
                   context_json, current_step, error, trace_id, spec_json,
                   created_at, started_at, finished_at)
                   VALUES ($1,$2,$3,$4,$5::jsonb,$6,$7,$8,$9::jsonb,$10,$11,$12)""",
                run.run_id, run.workflow_id, run.workflow_name, run.status.value,
                _dumps(run.context), run.current_step, run.error, run.trace_id,
                _dumps(run.spec_json) if run.spec_json else None,
                run.created_at, run.started_at, run.finished_at,
            )
        return run

    async def get_run(self, run_id: str) -> WorkflowRun | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM workflow_runs WHERE run_id = $1", run_id)
        return self._row_to_run(row) if row else None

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
        return [self._row_to_run(row) for row in rows]

    async def update_run(self, run: WorkflowRun) -> WorkflowRun:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """UPDATE workflow_runs SET status=$1, context_json=$2::jsonb,
                   current_step=$3, error=$4, started_at=$5, finished_at=$6,
                   spec_json=$7::jsonb WHERE run_id=$8""",
                run.status.value, _dumps(run.context), run.current_step, run.error,
                run.started_at, run.finished_at,
                _dumps(run.spec_json) if run.spec_json else None, run.run_id,
            )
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
        if context is not None:
            params.append(_dumps(context))
            assignments.append(f"context_json = ${len(params)}::jsonb")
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
            result = await conn.execute(
                f"UPDATE workflow_runs SET {', '.join(assignments)} "
                f"WHERE run_id = ${len(params)}",
                *params,
            )
        if result.endswith("0"):
            raise NotFoundError(f"运行实例不存在: {run_id}")

    # ---------- step_runs ----------

    def _row_to_step(self, row: Any) -> StepRun:
        return StepRun(
            step_run_id=row["step_run_id"],
            run_id=row["run_id"],
            step_id=row["step_id"],
            step_type=row["step_type"],
            status=row["status"],
            attempt=row["attempt"],
            input_json=_loads(row["input_json"]),
            output_json=_loads(row["output_json"]),
            error=row["error"],
            next_step=row["next_step"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )

    async def save_step_run(self, step_run: StepRun) -> StepRun:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO step_runs (step_run_id, run_id, step_id, step_type, status,
                   attempt, input_json, output_json, error, next_step, started_at, finished_at)
                   VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb,$8::jsonb,$9,$10,$11,$12)
                   ON CONFLICT (step_run_id) DO UPDATE SET status=EXCLUDED.status,
                        attempt=EXCLUDED.attempt, input_json=EXCLUDED.input_json,
                        output_json=EXCLUDED.output_json, error=EXCLUDED.error,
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
                           status, attempt, input_json, output_json, error, next_step,
                           started_at, finished_at)
                           VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb,$8::jsonb,$9,$10,$11,$12)
                           ON CONFLICT (step_run_id) DO UPDATE SET status=EXCLUDED.status,
                                attempt=EXCLUDED.attempt, input_json=EXCLUDED.input_json,
                                output_json=EXCLUDED.output_json, error=EXCLUDED.error,
                                next_step=EXCLUDED.next_step, started_at=EXCLUDED.started_at,
                                finished_at=EXCLUDED.finished_at""",
                        step_run.step_run_id, step_run.run_id, step_run.step_id,
                        step_run.step_type, step_run.status.value, step_run.attempt,
                        _dumps(step_run.input_json), _dumps(step_run.output_json),
                        step_run.error, step_run.next_step, step_run.started_at,
                        step_run.finished_at,
                    )
                result = await conn.execute(
                    """UPDATE workflow_runs SET status=$1, context_json=$2::jsonb,
                       current_step=$3, error=$4, started_at=$5, finished_at=$6,
                       spec_json=$7::jsonb WHERE run_id=$8""",
                    run.status.value, _dumps(run.context), run.current_step, run.error,
                    run.started_at, run.finished_at,
                    _dumps(run.spec_json) if run.spec_json else None, run.run_id,
                )
                if result.endswith("0"):
                    raise NotFoundError(f"运行实例不存在: {run.run_id}")

    # ---------- approvals ----------

    def _row_to_approval(self, row: Any) -> ApprovalRequest:
        return ApprovalRequest(
            approval_id=row["approval_id"],
            run_id=row["run_id"],
            step_id=row["step_id"],
            title=row["title"],
            prompt=row["prompt"],
            payload=_loads(row["payload_json"]),
            decision=row["decision"],
            comment=row["comment"],
            approver=row["approver"],
            created_at=row["created_at"],
            resolved_at=row["resolved_at"],
        )

    async def create_approval(self, request: ApprovalRequest) -> ApprovalRequest:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO approvals (approval_id, run_id, step_id, title, prompt,
                   payload_json, decision, comment, approver, created_at, resolved_at)
                   VALUES ($1,$2,$3,$4,$5,$6::jsonb,$7,$8,$9,$10,$11)""",
                request.approval_id, request.run_id, request.step_id, request.title,
                request.prompt, _dumps(request.payload),
                request.decision.value if request.decision else None,
                request.comment, request.approver, request.created_at,
                request.resolved_at,
            )
        return request

    async def get_approval(self, approval_id: str) -> ApprovalRequest | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM approvals WHERE approval_id = $1", approval_id
            )
        return self._row_to_approval(row) if row else None

    async def get_pending_approval(self, run_id: str,
                                   step_id: str) -> ApprovalRequest | None:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT * FROM approvals WHERE run_id = $1 AND step_id = $2
                   AND decision IS NULL ORDER BY created_at DESC LIMIT 1""",
                run_id, step_id,
            )
        return self._row_to_approval(row) if row else None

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
        return [self._row_to_approval(row) for row in rows]

    # ---------- idempotency ----------

    def _row_to_idem(self, row: Any) -> IdempotencyRecord:
        return IdempotencyRecord(
            idempotency_key=row["idempotency_key"],
            run_id=row["run_id"],
            step_id=row["step_id"],
            status=row["status"],
            output_json=_loads(row["output_json"]),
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
                return existing
            if existing.status == IdempotencyStatus.PENDING:
                raise ConflictError(f"幂等键正在执行中: {record.idempotency_key}")
        async with self.pool.acquire() as conn:
            try:
                if existing is None:
                    await conn.execute(
                        """INSERT INTO idempotency_records (idempotency_key, run_id,
                           step_id, status, output_json, error, created_at, expires_at)
                           VALUES ($1,$2,$3,$4,$5::jsonb,$6,$7,$8)""",
                        record.idempotency_key, record.run_id, record.step_id,
                        record.status.value, _dumps(record.output_json), record.error,
                        record.created_at, record.expires_at,
                    )
                else:
                    await conn.execute(
                        """UPDATE idempotency_records SET status=$1, run_id=$2, step_id=$3,
                           output_json=$4::jsonb, error=NULL, created_at=$5, expires_at=$6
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
            result = await conn.execute(
                """UPDATE idempotency_records SET status=$1, output_json=$2::jsonb,
                   error=NULL WHERE idempotency_key=$3""",
                IdempotencyStatus.COMPLETED.value, _dumps(output), key,
            )
        if result.endswith("0"):
            raise NotFoundError(f"幂等键不存在: {key}")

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
            input_json=_loads(row["input_json"]),
            last_run_at=row["last_run_at"],
            next_run_at=row["next_run_at"],
            created_at=row["created_at"],
        )

    async def save_schedule(self, record: ScheduleRecord) -> ScheduleRecord:
        async with self.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO schedules (schedule_id, workflow_id, cron_expr, is_active,
                   input_json, last_run_at, next_run_at, created_at)
                   VALUES ($1,$2,$3,$4,$5::jsonb,$6,$7,$8)
                   ON CONFLICT (schedule_id) DO UPDATE SET workflow_id=EXCLUDED.workflow_id,
                        cron_expr=EXCLUDED.cron_expr, is_active=EXCLUDED.is_active,
                        input_json=EXCLUDED.input_json,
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
