"""行模型 / JSON 文本编解码小工具。"""

from __future__ import annotations

import json
from typing import Any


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
