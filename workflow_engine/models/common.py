"""纯数据模型公共工具：时间戳与 ID 生成器（无外部业务依赖）。"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime


def utc_now_iso() -> str:
    """返回当前 UTC 时间，格式为 ISO 8601 秒级 `YYYY-MM-DDTHH:MM:SSZ`。"""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id(prefix: str) -> str:
    """生成 `<prefix>_<16hex>` 形式的标准 ID。

    Args:
        prefix: ID 前缀，如 `run`、`sr`、`tr`、`sp`、`ap`、`idem`、`sch`。

    Returns:
        形如 `run_3f9a1c2b7d4e5a01` 的字符串。
    """
    return f"{prefix}_{secrets.token_hex(8)}"


def new_run_id() -> str:
    """生成新的运行实例 ID（`run_<16hex>`）。"""
    return new_id("run")


def new_step_run_id() -> str:
    """生成新的步骤运行 ID（`sr_<16hex>`）。"""
    return new_id("sr")


def new_trace_id() -> str:
    """生成新的追踪链路 ID（`tr_<16hex>`）。"""
    return new_id("tr")


def new_span_id() -> str:
    """生成新的调用树 span ID（`sp_<16hex>`）。"""
    return new_id("sp")


def new_approval_id() -> str:
    """生成新的审批请求 ID（`ap_<16hex>`）。"""
    return new_id("ap")


def new_schedule_id() -> str:
    """生成新的定时调度 ID（`sch_<16hex>`）。"""
    return new_id("sch")
