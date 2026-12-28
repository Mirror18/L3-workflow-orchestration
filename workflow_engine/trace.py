"""Trace 追踪模块：按层间契约向 `$AICODING_TRACE_DIR` 追加 JSONL 事件。

事件字段严格对齐父仓库 `docs/integration.md`：
`ts, trace_id, span_id, parent_id, layer, kind, name, model,
input_tokens, output_tokens, cost_usd, latency_ms, status, error, attrs`。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from workflow_engine.models.common import new_span_id, new_trace_id, utc_now_iso

TRACE_FILENAME = "trace.jsonl"
LAYER = "L3"

VALID_KINDS = {
    "llm",
    "tool",
    "agent_run",
    "workflow_step",
    "workflow_run",
    "approval",
    "eval",
    "app_task",
}


_TRACE_ID_RE = re.compile(r"^tr_[A-Za-z0-9_-]{1,64}$")


def normalize_trace_id(value: str | None) -> str:
    """校验/补齐 trace_id：合法上游 `tr_*` 原样保留，缺失或非法时生成新的 `tr_<16hex>`。

    上游层（L4 / L5 等）可能使用 `tr_eval_<hex>`、`tr_<ts>_<hex>` 等格式，
    trace_id 对下游是不透明标识，必须原样透传才能保证全链路同一 trace_id。
    """
    if value and _TRACE_ID_RE.match(value):
        return value
    return new_trace_id()


class TraceWriter:
    """JSONL 事件写入器（无隐式全局状态，显式注入目录）。"""

    def __init__(self, trace_dir: str | Path = "./traces") -> None:
        self.trace_dir = Path(trace_dir)
        self.path = self.trace_dir / TRACE_FILENAME

    def ensure_dir(self) -> None:
        """确保 Trace 目录存在。"""
        self.trace_dir.mkdir(parents=True, exist_ok=True)

    def write_event(
        self,
        *,
        kind: str,
        name: str,
        trace_id: str | None = None,
        span_id: str | None = None,
        parent_id: str | None = None,
        model: str | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost_usd: float = 0.0,
        latency_ms: int = 0,
        status: str = "ok",
        error: str | None = None,
        attrs: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """追加写入一条标准 Trace 事件并返回事件字典。

        副作用：在 `trace.jsonl` 末尾追加一行 JSON。
        """
        if kind not in VALID_KINDS:
            raise ValueError(f"非法 Trace kind: {kind}（合法值: {sorted(VALID_KINDS)}）")
        import os
        import sys
        use_db = False
        try:
            root = str(Path(__file__).resolve().parents[2])
            if root not in sys.path:
                sys.path.insert(0, root)
            from platform_bridge.trace_client import backend
            use_db = backend() == "db"
        except Exception:  # noqa: BLE001
            use_db = os.environ.get("AICODING_TRACE_BACKEND", "file").lower() == "db"
        if use_db:
            try:
                from platform_bridge.trace_client import write_event
                write_event({
                    "ts": utc_now_iso(), "trace_id": normalize_trace_id(trace_id),
                    "span_id": span_id or new_span_id(), "parent_id": parent_id,
                    "layer": LAYER, "kind": kind, "name": name, "model": model,
                    "input_tokens": int(input_tokens), "output_tokens": int(output_tokens),
                    "cost_usd": float(cost_usd),
                    "latency_ms": int(latency_ms), "status": status, "error": error,
                    "attrs": attrs or {},
                }, trace_dir=self.trace_dir)
                return {"trace_id": normalize_trace_id(trace_id), "span_id": span_id or new_span_id()}
            except Exception as exc:  # noqa: BLE001
                import logging
                logging.getLogger(__name__).warning(
                    "event=degrade component=trace_db reason=insert_failed fallback=jsonl trace_id=%s error=%s",
                    trace_id, exc)
        event: dict[str, Any] = {
            "ts": utc_now_iso(),
            "trace_id": normalize_trace_id(trace_id),
            "span_id": span_id or new_span_id(),
            "parent_id": parent_id,
            "layer": LAYER,
            "kind": kind,
            "name": name,
            "model": model,
            "input_tokens": int(input_tokens),
            "output_tokens": int(output_tokens),
            "cost_usd": float(cost_usd),
            "latency_ms": int(latency_ms),
            "status": status,
            "error": error,
            "attrs": attrs or {},
        }
        self.ensure_dir()
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event

    def write_workflow_run(self, *, run_id: str, status: str, trace_id: str | None = None,
                     span_id: str | None = None, parent_id: str | None = None,
                     latency_ms: int = 0, error: str | None = None,
                     attrs: dict[str, Any] | None = None) -> dict[str, Any]:
        """写入 `workflow_run` 事件（工作流启动/结束）。"""
        payload = {"run_id": run_id}
        payload.update(attrs or {})
        return self.write_event(
            kind="workflow_run",
            name=f"workflow_run:{run_id}",
            trace_id=trace_id,
            span_id=span_id,
            parent_id=parent_id,
            status=status,
            latency_ms=latency_ms,
            error=error,
            attrs=payload,
        )

    def write_workflow_step(self, *, run_id: str, step_id: str, step_type: str, status: str,
                      trace_id: str | None = None, parent_id: str | None = None,
                      span_id: str | None = None, attempt: int = 0, latency_ms: int = 0,
                      error: str | None = None, model: str | None = None,
                      input_tokens: int = 0, output_tokens: int = 0,
                      attrs: dict[str, Any] | None = None) -> dict[str, Any]:
        """写入 `workflow_step` 事件（每个步骤的执行记录）。"""
        payload = {
            "run_id": run_id,
            "step_id": step_id,
            "step_type": step_type,
            "attempt": attempt,
        }
        payload.update(attrs or {})
        return self.write_event(
            kind="workflow_step",
            name=f"{step_type}:{step_id}",
            trace_id=trace_id,
            span_id=span_id,
            parent_id=parent_id,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
            status=status,
            error=error,
            attrs=payload,
        )

    def write_approval(self, *, run_id: str, step_id: str, decision: str | None,
                 trace_id: str | None = None, span_id: str | None = None,
                 parent_id: str | None = None,
                 latency_ms: int = 0, status: str = "ok",
                 comment: str | None = None) -> dict[str, Any]:
        """写入 `approval` 事件（审批挂起或决策）。"""
        return self.write_event(
            kind="approval",
            name=f"approval:{step_id}",
            trace_id=trace_id,
            span_id=span_id,
            parent_id=parent_id,
            status=status,
            latency_ms=latency_ms,
            attrs={
                "run_id": run_id,
                "step_id": step_id,
                "decision": decision,
                "comment": comment,
            },
        )

    def read_events(self, trace_id: str | None = None) -> list[dict[str, Any]]:
        """读取已写入的 Trace 事件（可选按 trace_id 过滤，用于测试与导出）。"""
        if not self.path.exists():
            return []
        events: list[dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                event = json.loads(line)
                if trace_id is None or event.get("trace_id") == trace_id:
                    events.append(event)
        return events
