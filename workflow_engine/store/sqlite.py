"""SQLite 存储实现（基于 aiosqlite）：免外部服务，供单元测试与本地单机使用。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import aiosqlite

from workflow_engine.models.approval import ApprovalRequest
from workflow_engine.models.execution import StepRun, WorkflowRun
from workflow_engine.models.idempotency import IdempotencyRecord, IdempotencyStatus
from workflow_engine.models.schedule import ScheduleRecord
from workflow_engine.models.workflow import WorkflowRecord
from workflow_engine.models.common import utc_now_iso
from workflow_engine.store.base import ConflictError, NotFoundError, WorkflowStore

SCHEMA = """
CREATE TABLE IF NOT EXISTS workflows (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workflow_runs (
    run_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    workflow_name TEXT,
    status TEXT NOT NULL,
    context_json TEXT NOT NULL,
    current_step TEXT,
    error TEXT,
    trace_id TEXT NOT NULL,
    spec_json TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS step_runs (
    step_run_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    step_type TEXT NOT NULL,
    status TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    input_json TEXT NOT NULL,
    output_json TEXT NOT NULL,
    error TEXT,
    next_step TEXT,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_step_runs_run ON step_runs(run_id);
CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    title TEXT,
    prompt TEXT,
    payload_json TEXT NOT NULL,
    decision TEXT,
    comment TEXT,
    approver TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT
);
CREATE TABLE IF NOT EXISTS idempotency_records (
    idempotency_key TEXT PRIMARY KEY,
    run_id TEXT,
    step_id TEXT,
    status TEXT NOT NULL,
    output_json TEXT NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT
);
CREATE TABLE IF NOT EXISTS schedules (
    schedule_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    cron_expr TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    input_json TEXT NOT NULL,
    last_run_at TEXT,
    next_run_at TEXT,
    created_at TEXT NOT NULL
);
"""


def _dumps(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False)


def _loads(value: str | None) -> Any:
    if not value:
        return {}
    return json.loads(value)


class SQLiteStore(WorkflowStore):
    """SQLite 持久化实现（单文件或 `:memory:`）。"""

    def __init__(self, path: str = "./data/workflow.db", *, uri: str | None = None) -> None:
        self.path = path
        self.uri = uri
        self._conn: aiosqlite.Connection | None = None

    @classmethod
    def from_url(cls, url: str) -> SQLiteStore:
        """从 `sqlite:///path/to/file.db` 或 `sqlite://:memory:` 构造。

        `sqlite:///:memory:` 保持单连接内存库；文件库自动创建父目录。
        """
        target = url.split("://", 1)[1]
        target = target.lstrip("/") if target.startswith("/") else target
        if target in {":memory:", "memory:", ""}:
            return cls(":memory:", uri="file::memory:?cache=shared")
        if target.startswith("./"):
            target = target[2:]
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        return cls(target, uri=f"file:{target}?cache=shared")

    async def initialize(self) -> None:
        if self._conn is not None:
            return
        if self.path != ":memory:" and self.uri and self.uri.startswith("file::memory:"):
            self.uri = None
        self._conn = await aiosqlite.connect(
            f"{self.uri}" if self.uri else self.path, uri=bool(self.uri)
        )
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(SCHEMA)
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("存储未初始化，请先 await store.initialize()")
        return self._conn

    # ---------- workflows ----------

    async def save_workflow(self, record: WorkflowRecord) -> WorkflowRecord:
        await self.conn.execute(
            """INSERT INTO workflows (id, name, version, spec_json, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET name=excluded.name, version=excluded.version,
                    spec_json=excluded.spec_json, updated_at=excluded.updated_at""",
            (
                record.id,
                record.name,
                record.version,
                _dumps(record.spec_json),
                record.created_at,
                record.updated_at,
            ),
        )
        await self.conn.commit()
        return record

    async def get_workflow(self, workflow_id: str) -> WorkflowRecord | None:
        cursor = await self.conn.execute("SELECT * FROM workflows WHERE id = ?", (workflow_id,))
        row = await cursor.fetchone()
        await cursor.close()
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
        cursor = await self.conn.execute("SELECT * FROM workflows ORDER BY created_at")
        rows = await cursor.fetchall()
        await cursor.close()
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

    def _row_to_run(self, row: aiosqlite.Row) -> WorkflowRun:
        return WorkflowRun(
            run_id=row["run_id"],
            workflow_id=row["workflow_id"],
            workflow_name=row["workflow_name"],
            status=row["status"],
            context=_loads(row["context_json"]),
            current_step=row["current_step"],
            error=row["error"],
            trace_id=row["trace_id"],
            created_at=row["created_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            spec_json=_loads(row["spec_json"]) if row["spec_json"] else None,
        )

    async def create_run(self, run: WorkflowRun) -> WorkflowRun:
        await self.conn.execute(
            """INSERT INTO workflow_runs (run_id, workflow_id, workflow_name, status,
               context_json, current_step, error, trace_id, spec_json,
               created_at, started_at, finished_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run.run_id,
                run.workflow_id,
                run.workflow_name,
                run.status.value,
                _dumps(run.context),
                run.current_step,
                run.error,
                run.trace_id,
                _dumps(run.spec_json) if run.spec_json else None,
                run.created_at,
                run.started_at,
                run.finished_at,
            ),
        )
        await self.conn.commit()
        return run

    async def get_run(self, run_id: str) -> WorkflowRun | None:
        cursor = await self.conn.execute(
            "SELECT * FROM workflow_runs WHERE run_id = ?", (run_id,)
        )
        row = await cursor.fetchone()
        await cursor.close()
        return self._row_to_run(row) if row else None

    async def list_runs(self, status: str | None = None,
                        workflow_id: str | None = None) -> list[WorkflowRun]:
        sql = "SELECT * FROM workflow_runs"
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if workflow_id:
            clauses.append("workflow_id = ?")
            params.append(workflow_id)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at"
        cursor = await self.conn.execute(sql, params)
        rows = await cursor.fetchall()
        await cursor.close()
        return [self._row_to_run(row) for row in rows]

    async def update_run(self, run: WorkflowRun) -> WorkflowRun:
        await self.conn.execute(
            """UPDATE workflow_runs SET status=?, context_json=?, current_step=?, error=?,
               started_at=?, finished_at=?, spec_json=? WHERE run_id=?""",
            (
                run.status.value,
                _dumps(run.context),
                run.current_step,
                run.error,
                run.started_at,
                run.finished_at,
                _dumps(run.spec_json) if run.spec_json else None,
                run.run_id,
            ),
        )
        await self.conn.commit()
        return run

    async def update_run_status(self, run_id: str, status: str, *,
                                error: str | None = None,
                                context: dict[str, Any] | None = None,
                                current_step: str | None = None,
                                finished_at: str | None = None,
                                started_at: str | None = None) -> None:
        fields: list[str] = ["status = ?"]
        params: list[Any] = [status]
        if error is not None:
            fields.append("error = ?")
            params.append(error)
        if context is not None:
            fields.append("context_json = ?")
            params.append(_dumps(context))
        if current_step is not None:
            fields.append("current_step = ?")
            params.append(current_step)
        if finished_at is not None:
            fields.append("finished_at = ?")
            params.append(finished_at)
        if started_at is not None:
            fields.append("started_at = ?")
            params.append(started_at)
        params.append(run_id)
        cursor = await self.conn.execute(
            f"UPDATE workflow_runs SET {', '.join(fields)} WHERE run_id = ?", params
        )
        if cursor.rowcount == 0:
            await cursor.close()
            raise NotFoundError(f"运行实例不存在: {run_id}")
        await cursor.close()
        await self.conn.commit()

    # ---------- step_runs ----------

    def _row_to_step(self, row: aiosqlite.Row) -> StepRun:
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
        await self.conn.execute(
            """INSERT INTO step_runs (step_run_id, run_id, step_id, step_type, status,
               attempt, input_json, output_json, error, next_step, started_at, finished_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(step_run_id) DO UPDATE SET status=excluded.status,
                    attempt=excluded.attempt, input_json=excluded.input_json,
                    output_json=excluded.output_json, error=excluded.error,
                    next_step=excluded.next_step, started_at=excluded.started_at,
                    finished_at=excluded.finished_at""",
            (
                step_run.step_run_id,
                step_run.run_id,
                step_run.step_id,
                step_run.step_type,
                step_run.status.value,
                step_run.attempt,
                _dumps(step_run.input_json),
                _dumps(step_run.output_json),
                step_run.error,
                step_run.next_step,
                step_run.started_at,
                step_run.finished_at,
            ),
        )
        await self.conn.commit()
        return step_run

    async def get_step_run(self, step_run_id: str) -> StepRun | None:
        cursor = await self.conn.execute(
            "SELECT * FROM step_runs WHERE step_run_id = ?", (step_run_id,)
        )
        row = await cursor.fetchone()
        await cursor.close()
        return self._row_to_step(row) if row else None

    async def list_step_runs(self, run_id: str) -> list[StepRun]:
        cursor = await self.conn.execute(
            "SELECT * FROM step_runs WHERE run_id = ? ORDER BY rowid", (run_id,)
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [self._row_to_step(row) for row in rows]

    async def latest_step_run(self, run_id: str, step_id: str) -> StepRun | None:
        cursor = await self.conn.execute(
            """SELECT * FROM step_runs WHERE run_id = ? AND step_id = ?
               ORDER BY attempt DESC, rowid DESC LIMIT 1""",
            (run_id, step_id),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return self._row_to_step(row) if row else None

    async def checkpoint(self, run: WorkflowRun, step_run: StepRun | None = None) -> None:
        try:
            if step_run is not None:
                await self.conn.execute(
                    """INSERT INTO step_runs (step_run_id, run_id, step_id, step_type, status,
                       attempt, input_json, output_json, error, next_step, started_at, finished_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(step_run_id) DO UPDATE SET status=excluded.status,
                            attempt=excluded.attempt, input_json=excluded.input_json,
                            output_json=excluded.output_json, error=excluded.error,
                            next_step=excluded.next_step, started_at=excluded.started_at,
                            finished_at=excluded.finished_at""",
                    (
                        step_run.step_run_id,
                        step_run.run_id,
                        step_run.step_id,
                        step_run.step_type,
                        step_run.status.value,
                        step_run.attempt,
                        _dumps(step_run.input_json),
                        _dumps(step_run.output_json),
                        step_run.error,
                        step_run.next_step,
                        step_run.started_at,
                        step_run.finished_at,
                    ),
                )
            cursor = await self.conn.execute(
                """UPDATE workflow_runs SET status=?, context_json=?, current_step=?, error=?,
                   started_at=?, finished_at=?, spec_json=? WHERE run_id=?""",
                (
                    run.status.value,
                    _dumps(run.context),
                    run.current_step,
                    run.error,
                    run.started_at,
                    run.finished_at,
                    _dumps(run.spec_json) if run.spec_json else None,
                    run.run_id,
                ),
            )
            if cursor.rowcount == 0:
                await cursor.close()
                await self.conn.rollback()
                raise NotFoundError(f"运行实例不存在: {run.run_id}")
            await cursor.close()
            await self.conn.commit()
        except (NotFoundError, ConflictError):
            raise
        except Exception as exc:  # pragma: no cover - 事务回滚保护
            await self.conn.rollback()
            raise ConflictError(f"Checkpoint 写入失败: {exc}") from exc

    # ---------- approvals ----------

    def _row_to_approval(self, row: aiosqlite.Row) -> ApprovalRequest:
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
        await self.conn.execute(
            """INSERT INTO approvals (approval_id, run_id, step_id, title, prompt,
               payload_json, decision, comment, approver, created_at, resolved_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                request.approval_id,
                request.run_id,
                request.step_id,
                request.title,
                request.prompt,
                _dumps(request.payload),
                request.decision.value if request.decision else None,
                request.comment,
                request.approver,
                request.created_at,
                request.resolved_at,
            ),
        )
        await self.conn.commit()
        return request

    async def get_approval(self, approval_id: str) -> ApprovalRequest | None:
        cursor = await self.conn.execute(
            "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
        )
        row = await cursor.fetchone()
        await cursor.close()
        return self._row_to_approval(row) if row else None

    async def get_pending_approval(self, run_id: str,
                                   step_id: str) -> ApprovalRequest | None:
        cursor = await self.conn.execute(
            """SELECT * FROM approvals WHERE run_id = ? AND step_id = ?
               AND decision IS NULL ORDER BY created_at DESC LIMIT 1""",
            (run_id, step_id),
        )
        row = await cursor.fetchone()
        await cursor.close()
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
        await self.conn.execute(
            """UPDATE approvals SET decision=?, comment=?, approver=?, resolved_at=?
               WHERE approval_id=? AND decision IS NULL""",
            (decision, comment, approver, resolved_at, approval_id),
        )
        await self.conn.commit()
        record.decision = decision
        record.comment = comment
        record.approver = approver
        record.resolved_at = resolved_at
        return record

    async def list_approvals(self, run_id: str) -> list[ApprovalRequest]:
        cursor = await self.conn.execute(
            "SELECT * FROM approvals WHERE run_id = ? ORDER BY created_at", (run_id,)
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [self._row_to_approval(row) for row in rows]

    # ---------- idempotency ----------

    def _row_to_idem(self, row: aiosqlite.Row) -> IdempotencyRecord:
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
        cursor = await self.conn.execute(
            "SELECT * FROM idempotency_records WHERE idempotency_key = ?", (key,)
        )
        row = await cursor.fetchone()
        await cursor.close()
        return self._row_to_idem(row) if row else None

    async def acquire_idempotency(self, record: IdempotencyRecord) -> IdempotencyRecord | None:
        existing = await self.get_idempotency(record.idempotency_key)
        if existing is not None:
            if existing.status == IdempotencyStatus.COMPLETED:
                return existing
            if existing.status == IdempotencyStatus.PENDING:
                raise ConflictError(f"幂等键正在执行中: {record.idempotency_key}")
            # FAILED 允许重新抢占（重试场景）
            await self.conn.execute(
                """UPDATE idempotency_records SET status=?, run_id=?, step_id=?,
                   output_json=?, error=NULL, created_at=?, expires_at=?
                   WHERE idempotency_key=? AND status=?""",
                (
                    record.status.value,
                    record.run_id,
                    record.step_id,
                    _dumps(record.output_json),
                    record.created_at,
                    record.expires_at,
                    record.idempotency_key,
                    IdempotencyStatus.FAILED.value,
                ),
            )
            await self.conn.commit()
            return None
        try:
            await self.conn.execute(
                """INSERT INTO idempotency_records (idempotency_key, run_id, step_id,
                   status, output_json, error, created_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    record.idempotency_key,
                    record.run_id,
                    record.step_id,
                    record.status.value,
                    _dumps(record.output_json),
                    record.error,
                    record.created_at,
                    record.expires_at,
                ),
            )
            await self.conn.commit()
            return None
        except aiosqlite.IntegrityError as exc:
            raise ConflictError(f"幂等键并发抢占: {record.idempotency_key}") from exc

    async def commit_idempotency(self, key: str, output: dict[str, Any]) -> None:
        cursor = await self.conn.execute(
            """UPDATE idempotency_records SET status=?, output_json=?, error=NULL
               WHERE idempotency_key=?""",
            (IdempotencyStatus.COMPLETED.value, _dumps(output), key),
        )
        if cursor.rowcount == 0:
            await cursor.close()
            raise NotFoundError(f"幂等键不存在: {key}")
        await cursor.close()
        await self.conn.commit()

    async def fail_idempotency(self, key: str, error: str) -> None:
        await self.conn.execute(
            """UPDATE idempotency_records SET status=?, error=? WHERE idempotency_key=?""",
            (IdempotencyStatus.FAILED.value, error, key),
        )
        await self.conn.commit()

    # ---------- schedules ----------

    def _row_to_schedule(self, row: aiosqlite.Row) -> ScheduleRecord:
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
        await self.conn.execute(
            """INSERT INTO schedules (schedule_id, workflow_id, cron_expr, is_active,
               input_json, last_run_at, next_run_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(schedule_id) DO UPDATE SET workflow_id=excluded.workflow_id,
                    cron_expr=excluded.cron_expr, is_active=excluded.is_active,
                    input_json=excluded.input_json, last_run_at=excluded.last_run_at,
                    next_run_at=excluded.next_run_at""",
            (
                record.schedule_id,
                record.workflow_id,
                record.cron_expr,
                int(record.is_active),
                _dumps(record.input_json),
                record.last_run_at,
                record.next_run_at,
                record.created_at,
            ),
        )
        await self.conn.commit()
        return record

    async def get_schedule(self, schedule_id: str) -> ScheduleRecord | None:
        cursor = await self.conn.execute(
            "SELECT * FROM schedules WHERE schedule_id = ?", (schedule_id,)
        )
        row = await cursor.fetchone()
        await cursor.close()
        return self._row_to_schedule(row) if row else None

    async def list_schedules(self, active_only: bool = False) -> list[ScheduleRecord]:
        sql = "SELECT * FROM schedules"
        if active_only:
            sql += " WHERE is_active = 1"
        sql += " ORDER BY created_at"
        cursor = await self.conn.execute(sql)
        rows = await cursor.fetchall()
        await cursor.close()
        return [self._row_to_schedule(row) for row in rows]

    async def update_schedule(self, record: ScheduleRecord) -> ScheduleRecord:
        cursor = await self.conn.execute(
            """UPDATE schedules SET cron_expr=?, is_active=?, last_run_at=?,
               next_run_at=? WHERE schedule_id=?""",
            (
                record.cron_expr,
                int(record.is_active),
                record.last_run_at,
                record.next_run_at,
                record.schedule_id,
            ),
        )
        if cursor.rowcount == 0:
            await cursor.close()
            raise NotFoundError(f"调度记录不存在: {record.schedule_id}")
        await cursor.close()
        await self.conn.commit()
        return record
