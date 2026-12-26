"""安全表达式求值器：基于受限 AST，仅允许比较与逻辑运算，禁止 eval/exec。

支持语法子集：
    - 名称与属性：`steps.step_1.output.score`
    - 下标：`items[0]`、`flags["x"]`
    - 字面量：bool / int / float / str / None
    - 比较：`== != < <= > >=`
    - 逻辑：`and or not`
    - 容器/算术语（白名单内允许）：`+ - * / %`、`in`、`not in`
    - 函数白名单：`len`、`min`、`max`、`abs`、`round`、`str`、`int`、`float`、`bool`
"""

from __future__ import annotations

import ast
import operator
from typing import Any

MAX_EXPRESSION_LENGTH = 2000


class ExpressionError(ValueError):
    """表达式语法非法或求值失败。"""


_ALLOWED_BINOPS: dict[type[ast.operator], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
}

_ALLOWED_CMPOPS: dict[type[ast.cmpop], Any] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
}

_ALLOWED_FUNCTIONS: dict[str, Any] = {
    "len": len,
    "min": min,
    "max": max,
    "abs": abs,
    "round": round,
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "sum": sum,
    "any": any,
    "all": all,
}

_ALLOWED_UNARYOPS: dict[type[ast.unaryop], Any] = {
    ast.Not: operator.not_,
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


class _SafeEvaluator:
    """受限 AST 遍历求值器。"""

    def __init__(self, variables: dict[str, Any]) -> None:
        self.variables = variables or {}

    def visit(self, node: ast.AST) -> Any:
        method = getattr(self, f"_visit_{type(node).__name__}", None)
        if method is None:
            raise ExpressionError(f"不支持的表达式语法: {type(node).__name__}")
        return method(node)

    def _visit_Expression(self, node: ast.Expression) -> Any:
        return self.visit(node.body)

    def _visit_Constant(self, node: ast.Constant) -> Any:
        if isinstance(node.value, (bool, int, float, str)) or node.value is None:
            return node.value
        raise ExpressionError(f"不支持的常量类型: {type(node.value).__name__}")

    def _visit_Name(self, node: ast.Name) -> Any:
        if node.id in self.variables:
            return self.variables[node.id]
        if node.id in {"True", "False", "None"}:
            return {"True": True, "False": False, "None": None}[node.id]
        if node.id in _ALLOWED_FUNCTIONS:
            return _ALLOWED_FUNCTIONS[node.id]
        raise ExpressionError(f"未知变量: {node.id}")

    def _visit_Attribute(self, node: ast.Attribute) -> Any:
        if node.attr.startswith("_"):
            raise ExpressionError(f"禁止访问私有属性: {node.attr}")
        base = self.visit(node.value)
        if isinstance(base, dict):
            if node.attr in base:
                return base[node.attr]
            raise ExpressionError(f"属性不存在: {node.attr}")
        try:
            return getattr(base, node.attr)
        except AttributeError as exc:
            raise ExpressionError(f"属性不存在: {node.attr}") from exc

    def _visit_Subscript(self, node: ast.Subscript) -> Any:
        target = self.visit(node.value)
        index = self.visit(node.slice)
        try:
            return target[index]
        except (KeyError, IndexError, TypeError) as exc:
            raise ExpressionError(f"下标访问失败: {index!r}") from exc

    def _visit_Slice(self, node: ast.Slice) -> slice:
        lower = self.visit(node.lower) if node.lower else None
        upper = self.visit(node.upper) if node.upper else None
        step = self.visit(node.step) if node.step else None
        return slice(lower, upper, step)

    def _visit_List(self, node: ast.List) -> list[Any]:
        return [self.visit(item) for item in node.elts]

    def _visit_Tuple(self, node: ast.Tuple) -> tuple[Any, ...]:
        return tuple(self.visit(item) for item in node.elts)

    def _visit_Set(self, node: ast.Set) -> set[Any]:
        return {self.visit(item) for item in node.elts}

    def _visit_Dict(self, node: ast.Dict) -> dict[Any, Any]:
        return {
            self.visit(key): self.visit(value)
            for key, value in zip(node.keys, node.values, strict=True)
        }

    def _visit_BoolOp(self, node: ast.BoolOp) -> Any:
        if isinstance(node.op, ast.And):
            result: Any = True
            for value in node.values:
                result = self.visit(value)
                if not result:
                    return result
            return result
        if isinstance(node.op, ast.Or):
            result: Any = False
            for value in node.values:
                result = self.visit(value)
                if result:
                    return result
            return result
        raise ExpressionError(f"不支持的布尔运算: {type(node.op).__name__}")

    def _visit_UnaryOp(self, node: ast.UnaryOp) -> Any:
        op = _ALLOWED_UNARYOPS.get(type(node.op))
        if op is None:
            raise ExpressionError(f"不支持的一元运算: {type(node.op).__name__}")
        return op(self.visit(node.operand))

    def _visit_BinOp(self, node: ast.BinOp) -> Any:
        op = _ALLOWED_BINOPS.get(type(node.op))
        if op is None:
            raise ExpressionError(f"不支持的二元运算: {type(node.op).__name__}")
        try:
            return op(self.visit(node.left), self.visit(node.right))
        except Exception as exc:
            raise ExpressionError(f"二元运算失败: {exc}") from exc

    def _visit_Compare(self, node: ast.Compare) -> Any:
        left = self.visit(node.left)
        for op_node, comparator in zip(node.ops, node.comparators, strict=True):
            op = _ALLOWED_CMPOPS.get(type(op_node))
            if op is None:
                raise ExpressionError(f"不支持的比较运算: {type(op_node).__name__}")
            right = self.visit(comparator)
            try:
                ok = op(left, right)
            except TypeError as exc:
                raise ExpressionError(f"比较运算失败: {exc}") from exc
            if not ok:
                return False
            left = right
        return True

    def _visit_IfExp(self, node: ast.IfExp) -> Any:
        branch = node.body if self.visit(node.test) else node.orelse
        return self.visit(branch)

    def _visit_Call(self, node: ast.Call) -> Any:
        if not isinstance(node.func, ast.Name):
            raise ExpressionError("仅允许调用白名单内的具名函数")
        func = _ALLOWED_FUNCTIONS.get(node.func.id)
        if func is None:
            raise ExpressionError(f"函数不在白名单内: {node.func.id}")
        if node.keywords:
            raise ExpressionError("禁止关键字参数调用")
        args = [self.visit(arg) for arg in node.args]
        try:
            return func(*args)
        except Exception as exc:
            raise ExpressionError(f"函数调用失败: {node.func.id}: {exc}") from exc


def evaluate_expression(expression: str, variables: dict[str, Any] | None = None) -> Any:
    """安全求值一个表达式并返回结果。

    Args:
        expression: 表达式字符串，例如 `"steps.judge.output.score >= 80"`。
        variables: 变量表（如 `{"steps": ..., "inputs": ...}`）。

    Returns:
        表达式求值结果（通常为 bool）。

    Raises:
        ExpressionError: 语法非法、出现被禁语法或变量/属性缺失。
    """
    if not isinstance(expression, str) or not expression.strip():
        raise ExpressionError("表达式不能为空")
    if len(expression) > MAX_EXPRESSION_LENGTH:
        raise ExpressionError(f"表达式过长（上限 {MAX_EXPRESSION_LENGTH} 字符）")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError as exc:
        raise ExpressionError(f"表达式语法错误: {exc.msg} (第 {exc.lineno} 行)") from exc
    return _SafeEvaluator(variables or {}).visit(tree)


def evaluate_condition(expression: str, variables: dict[str, Any] | None = None) -> bool:
    """求值条件表达式并转换为布尔值结果。"""
    result = evaluate_expression(expression, variables)
    return bool(result)
