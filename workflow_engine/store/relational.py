"""关系化映射辅助：把边界 dict（spec/context/input/output/payload）与关系表互转。

存储真相源为关系表（l3.workflow_nodes / workflow_edges / workflow_node_io /
workflow_node_branches / workflow_run_variables / approval_payload_items），
Pydantic 模型的 dict 字段仅是边界视图，读写时双向映射。
"""
from __future__ import annotations

import json
from typing import Any


def encode_value(value: Any) -> tuple[str, str | None]:
    """Python 值 → (类型名, 文本)，写入强类型键值表。"""
    if value is None:
        return "string", None
    if isinstance(value, bool):
        return "bool", "true" if value else "false"
    if isinstance(value, int):
        return "int", str(value)
    if isinstance(value, float):
        return "float", str(value)
    if isinstance(value, (dict, list)):
        return "json", json.dumps(value, ensure_ascii=False)
    return "string", str(value)


def decode_value(value_type: str | None, raw: str | None) -> Any:
    """(类型名, 文本) → Python 值。"""
    if raw is None:
        return None
    kind = (value_type or "string").lower()
    if kind == "json":
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return raw
    if kind == "int":
        try:
            return int(raw)
        except ValueError:
            return raw
    if kind == "float":
        try:
            return float(raw)
        except ValueError:
            return raw
    if kind == "bool":
        return str(raw).lower() in {"1", "true", "yes"}
    return raw


def encode_dict(payload: dict[str, Any] | None) -> list[tuple[str, str, str | None]]:
    """dict → [(key, type, value)]，用于批量写键值表。"""
    out: list[tuple[str, str, str | None]] = []
    for key, value in (payload or {}).items():
        vtype, encoded = encode_value(value)
        out.append((str(key), vtype, encoded))
    return out


def decode_dict(rows: list[Any], *, key_attr: str = "item_key",
                type_attr: str = "item_type", value_attr: str = "item_value") -> dict[str, Any]:
    """键值表行列表 → dict（支持 asyncpg Record 与 dict）。"""
    merged: dict[str, Any] = {}
    for row in rows or []:
        try:
            key = row[key_attr]
            vtype = row[type_attr]
            value = row[value_attr]
        except (KeyError, TypeError, IndexError):
            key = getattr(row, key_attr)
            vtype = getattr(row, type_attr)
            value = getattr(row, value_attr)
        merged[str(key)] = decode_value(vtype, value)
    return merged


__all__ = ["encode_value", "decode_value", "encode_dict", "decode_dict"]
