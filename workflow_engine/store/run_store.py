"""运行实例、步骤记录、审批与调度存储。"""

from __future__ import annotations

from typing import Any

from workflow_engine.models.approval import ApprovalRequest
from workflow_engine.models.common import utc_now_iso
from workflow_engine.models.execution import StepRun, WorkflowRun
from workflow_engine.models.schedule import ScheduleRecord
from workflow_engine.store._codec import _dumps, _loads
from workflow_engine.store.base import ConflictError, NotFoundError
from workflow_engine.store.relational import decode_dict, decode_value, encode_dict, encode_value


class RunStoreMixin:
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
