"""崩溃模拟 worker：在独立进程中运行一个工作流，供 kill -9 断点恢复测试使用。

用法：python -m tests._crash_worker <db_path> <trace_dir> <counter_log>
"""

from __future__ import annotations

import asyncio
import sys

from workflow_engine.config import load_settings
from workflow_engine.engine.service import WorkflowService
from workflow_engine.store.sqlite import SQLiteStore
from workflow_engine.trace import TraceWriter

WORKFLOW_YAML = """
name: kill_recovery
steps:
  - id: s1
    type: tool
    params: {tool: s1, idempotent: false}
  - id: s2
    type: tool
    params: {tool: s2, idempotent: false}
  - id: s3
    type: tool
    params: {tool: s3, idempotent: false}
"""


def _make_tools(counter_log: str) -> dict:
    def recorder(name: str, *, sleep: float = 0.0):
        async def tool(args: dict) -> dict:
            with open(counter_log, "a", encoding="utf-8") as handle:
                handle.write(f"start:{name}\n")
                handle.flush()
            if sleep:
                await asyncio.sleep(sleep)
            with open(counter_log, "a", encoding="utf-8") as handle:
                handle.write(f"end:{name}\n")
                handle.flush()
            return {"tool": name}
        return tool

    return {
        "s1": recorder("s1"),
        "s2": recorder("s2", sleep=2.0),
        "s3": recorder("s3"),
    }


async def main(db_path: str, trace_dir: str, counter_log: str) -> None:
    settings = load_settings(env={
        "DATABASE_URL": f"sqlite:///{db_path}",
        "AICODING_TRACE_DIR": trace_dir,
        "AICODING_RETRY_BACKOFF_SECONDS": "0",
    })
    service = WorkflowService(
        settings=settings,
        store=SQLiteStore(db_path),
        trace_writer=TraceWriter(trace_dir),
        tools=_make_tools(counter_log),
    )
    await service.initialize()
    record = await service.register_workflow_text(WORKFLOW_YAML, workflow_id="wf_kill")
    run = await service.start_run(record.id)
    with open(counter_log, "a", encoding="utf-8") as handle:
        handle.write(f"run:{run.run_id}:{run.status.value}\n")
    await service.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2], sys.argv[3]))
