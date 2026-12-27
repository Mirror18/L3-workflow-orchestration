"""P1 Trace 模块测试：JSONL 字段完整性、trace_id 归一化与事件筛选。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workflow_engine.trace import TraceWriter, normalize_trace_id

REQUIRED_FIELDS = {
    "ts",
    "trace_id",
    "span_id",
    "parent_id",
    "layer",
    "kind",
    "name",
    "model",
    "input_tokens",
    "output_tokens",
    "cost_usd",
    "latency_ms",
    "status",
    "error",
    "attrs",
}


def test_normalize_trace_id() -> None:
    """合法 trace_id 原样返回，缺失/非法生成新的 tr_ 前缀 ID。"""
    assert normalize_trace_id("tr_0123456789abcdef") == "tr_0123456789abcdef"
    # 上游（L4 / L5）生成的合法 tr_* 形式原样透传，不因长度不同被改写
    assert normalize_trace_id("tr_eval_0123456789abcdef") == "tr_eval_0123456789abcdef"
    assert normalize_trace_id("tr_20261227061050_abcd1234") == "tr_20261227061050_abcd1234"
    generated_a = normalize_trace_id(None)
    generated_b = normalize_trace_id("bad-id")
    assert generated_a.startswith("tr_") and len(generated_a) == 19
    assert generated_b.startswith("tr_") and len(generated_b) == 19
    assert generated_a != generated_b


def test_write_event_jsonl_fields(trace_writer: TraceWriter) -> None:
    """写入事件落盘为单行 JSON 且字段齐全。"""
    event = trace_writer.write_event(
        kind="workflow_run",
        name="run_demo",
        trace_id="tr_0123456789abcdef",
        input_tokens=10,
        output_tokens=20,
        latency_ms=42,
        attrs={"run_id": "run_1"},
    )
    assert REQUIRED_FIELDS.issubset(event.keys())
    assert event["layer"] == "L3"
    assert event["trace_id"] == "tr_0123456789abcdef"
    assert event["span_id"].startswith("sp_")

    lines = trace_writer.path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload == event
    assert REQUIRED_FIELDS.issubset(payload.keys())


def test_append_multiple_events_and_filter(trace_writer: TraceWriter) -> None:
    """多次追加写入保持独立 trace_id，可按 trace_id 过滤读取。"""
    trace_a = "tr_aaaaaaaaaaaaaaaa"
    trace_b = "tr_bbbbbbbbbbbbbbbb"
    trace_writer.write_workflow_run(run_id="run_a", status="RUNNING", trace_id=trace_a)
    trace_writer.write_workflow_step(
        run_id="run_a", step_id="s1", step_type="llm", status="ok",
        trace_id=trace_a, span_id="sp_aaaa000000000001", attempt=0, latency_ms=5,
    )
    trace_writer.write_workflow_run(run_id="run_b", status="COMPLETED", trace_id=trace_b)

    assert len(trace_writer.read_events()) == 3
    events_a = trace_writer.read_events(trace_id=trace_a)
    assert len(events_a) == 2
    assert [e["kind"] for e in events_a] == ["workflow_run", "workflow_step"]
    assert events_a[1]["attrs"]["step_id"] == "s1"


def test_approval_event_and_parent_link(trace_writer: TraceWriter) -> None:
    """approval 事件记录决策与父 span 关联。"""
    event = trace_writer.write_approval(
        run_id="run_x", step_id="approve_gate", decision="approve",
        trace_id="tr_0123456789abcdef", parent_id="sp_parent00000001",
        comment="looks good",
    )
    assert event["kind"] == "approval"
    assert event["parent_id"] == "sp_parent00000001"
    assert event["attrs"]["decision"] == "approve"
    assert event["attrs"]["comment"] == "looks good"


def test_invalid_kind_rejected(trace_writer: TraceWriter) -> None:
    """非法 kind 被拒绝。"""
    with pytest.raises(ValueError, match="非法 Trace kind"):
        trace_writer.write_event(kind="unknown_kind", name="x")


def test_trace_dir_created_under_tmp(tmp_path: Path) -> None:
    """Trace 目录自动创建并落在指定目录下。"""
    writer = TraceWriter(tmp_path / "nested" / "traces")
    writer.write_workflow_run(run_id="run_1", status="RUNNING")
    assert writer.path.exists()
    assert writer.path.parent == tmp_path / "nested" / "traces"
