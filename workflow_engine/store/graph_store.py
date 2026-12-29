"""工作流定义与图结构存储（workflows / workflow_nodes / workflow_edges / node_io / branches / metadata）。"""

from __future__ import annotations

from typing import Any

from workflow_engine.models.workflow import WorkflowRecord
from workflow_engine.store._codec import _decode_io, _maybe_json, _loads
from workflow_engine.store.relational import decode_dict, encode_dict


class WorkflowGraphMixin:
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

