"""模板变量渲染：解析步骤 `input` 中的 `{{ path.to.value }}` 引用。

支持：
    - 点路径：`{{ steps.step_1.output.answer }}`
    - 下标：`{{ inputs.items[0] }}`
    - 整值替换：字段值为 `"{{ steps.a.output }}"` 时返回原始对象而非字符串
    - 混合插值：`"结果: {{ steps.a.output.text }}"` 内嵌到字符串
"""

from __future__ import annotations

import re
from typing import Any

from workflow_engine.parser.expression import ExpressionError, evaluate_expression

TEMPLATE_PATTERN = re.compile(r"\{\{\s*(.+?)\s*\}\}")
_FULL_TEMPLATE = re.compile(r"^\{\{\s*(.+?)\s*\}\}$")


def _lookup(path: str, variables: dict[str, Any]) -> Any:
    """按点路径/下标从变量表中取值，缺失时抛 ExpressionError。"""
    return evaluate_expression(path, variables)


def render_value(value: Any, variables: dict[str, Any]) -> Any:
    """递归渲染任意结构中的模板变量。"""
    if isinstance(value, str):
        full = _FULL_TEMPLATE.match(value)
        if full:
            return _lookup(full.group(1), variables)
        if TEMPLATE_PATTERN.search(value):
            def _replace(match: re.Match[str]) -> str:
                resolved = _lookup(match.group(1), variables)
                return resolved if isinstance(resolved, str) else str(resolved)

            return TEMPLATE_PATTERN.sub(_replace, value)
        return value
    if isinstance(value, dict):
        return {key: render_value(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [render_value(item, variables) for item in value]
    return value


def render_mapping(mapping: dict[str, Any], variables: dict[str, Any]) -> dict[str, Any]:
    """渲染输入映射字典。

    Raises:
        ExpressionError: 模板引用无法解析。
    """
    try:
        return render_value(mapping, variables)
    except ExpressionError:
        raise
