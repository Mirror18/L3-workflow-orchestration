"""P2 测试：安全表达式求值与模板变量渲染。"""

from __future__ import annotations

import pytest

from workflow_engine.parser.expression import (
    ExpressionError,
    evaluate_condition,
    evaluate_expression,
)
from workflow_engine.parser.template import render_mapping, render_value

VARIABLES = {
    "steps": {
        "judge": {"output": {"score": 85, "label": "good", "tags": ["a", "b"]}},
        "check": {"output": {"passed": True}},
    },
    "inputs": {"threshold": 80, "items": [{"id": 1}, {"id": 2}]},
}


def test_comparison_expressions() -> None:
    """常见比较表达式求值。"""
    assert evaluate_expression("steps.judge.output.score >= 80", VARIABLES) is True
    assert evaluate_expression("steps.judge.output.score < 80", VARIABLES) is False
    assert evaluate_expression("inputs.threshold == 80", VARIABLES) is True
    assert evaluate_expression("steps.judge.output.label == 'good'", VARIABLES) is True
    assert evaluate_expression("steps.judge.output.score != 100", VARIABLES) is True


def test_logical_expressions() -> None:
    """and / or / not 组合运算。"""
    assert evaluate_condition(
        "steps.judge.output.score >= 80 and steps.check.output.passed", VARIABLES
    )
    assert evaluate_condition(
        "steps.judge.output.score < 50 or steps.check.output.passed", VARIABLES
    )
    assert evaluate_condition("not (steps.judge.output.score < 50)", VARIABLES)


def test_container_access_and_membership() -> None:
    """下标、in、长度与白名单函数。"""
    assert evaluate_expression("inputs.items[0].id == 1", VARIABLES) is True
    assert evaluate_expression("'a' in steps.judge.output.tags", VARIABLES) is True
    assert evaluate_expression("len(inputs.items) == 2", VARIABLES) is True
    assert evaluate_expression("max([1, 5, 3]) == 5", VARIABLES) is True


def test_ternary_expression() -> None:
    """条件表达式（IfExp）与算术。"""
    assert evaluate_expression("1 + 2 * 3 == 7", VARIABLES) is True
    assert evaluate_expression("'high' if steps.judge.output.score > 80 else 'low'",
                               VARIABLES) == "high"


def test_unknown_variable_raises() -> None:
    """引用不存在的变量抛出 ExpressionError。"""
    with pytest.raises(ExpressionError, match="未知变量"):
        evaluate_expression("unknown.field == 1", VARIABLES)


def test_missing_attribute_raises() -> None:
    """引用不存在的属性抛出 ExpressionError。"""
    with pytest.raises(ExpressionError, match="属性不存在"):
        evaluate_expression("steps.judge.output.nope == 1", VARIABLES)


def test_syntax_error_raises() -> None:
    """语法错误抛出 ExpressionError。"""
    with pytest.raises(ExpressionError, match="语法错误"):
        evaluate_expression("1 ===", VARIABLES)


def test_empty_expression_rejected() -> None:
    """空表达式被拒绝。"""
    with pytest.raises(ExpressionError, match="不能为空"):
        evaluate_expression("   ", VARIABLES)


def test_overlong_expression_rejected() -> None:
    """超长表达式被拒绝。"""
    with pytest.raises(ExpressionError, match="过长"):
        evaluate_expression("1 == 1" + " or 1 == 1" * 500, VARIABLES)


@pytest.mark.parametrize(
    "dangerous",
    [
        "__import__('os').system('echo pwn')",
        "open('/etc/passwd').read()",
        "().__class__.__bases__",
        "eval('1+1')",
        "exec('import os')",
        "[x for x in [1,2]]",
        "lambda: 1",
        "globals()",
        "compile('1','','eval')",
        "1 .__dict__",
    ],
)
def test_dangerous_expressions_blocked(dangerous: str) -> None:
    """代码注入类表达式全部被拒绝（无 eval / 无任意调用 / 无推导式）。"""
    with pytest.raises(ExpressionError):
        evaluate_expression(dangerous, VARIABLES)


def test_template_render_full_value_keeps_type() -> None:
    """整值模板返回原对象类型而非字符串。"""
    rendered = render_value("{{ steps.judge.output }}", VARIABLES)
    assert isinstance(rendered, dict)
    assert rendered["score"] == 85


def test_template_render_interpolation() -> None:
    """字符串内嵌模板渲染为文本。"""
    rendered = render_value("分数是 {{ steps.judge.output.score }}", VARIABLES)
    assert rendered == "分数是 85"


def test_template_render_nested_mapping() -> None:
    """嵌套字典/列表递归渲染。"""
    mapping = {
        "task": "分析 {{ steps.judge.output.label }}",
        "items": ["{{ inputs.items[0].id }}", "固定值"],
        "meta": {"threshold": "{{ inputs.threshold }}"},
    }
    rendered = render_mapping(mapping, VARIABLES)
    assert rendered["task"] == "分析 good"
    assert rendered["items"][0] == 1
    assert rendered["items"][1] == "固定值"
    assert rendered["meta"]["threshold"] == 80


def test_template_unknown_reference_raises() -> None:
    """模板引用了不存在的路径抛出 ExpressionError。"""
    with pytest.raises(ExpressionError):
        render_value("{{ nope.missing }}", VARIABLES)
