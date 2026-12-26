"""工作流 DSL 解析与校验：YAML/JSON 加载、步骤引用校验与 DAG 循环依赖检测。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from workflow_engine.models.workflow import BranchSpec, StepSpec, StepType, WorkflowSpec

END_STEP = "END"


class WorkflowParseError(ValueError):
    """DSL 语法错误或结构校验失败（含行号信息）。"""


def _line_of(node: yaml.Node | None) -> int | None:
    if node is None:
        return None
    mark = getattr(node, "start_mark", None)
    return mark.line + 1 if mark else None


def _raise_with_line(message: str, line: int | None) -> None:
    if line is not None:
        raise WorkflowParseError(f"第 {line} 行: {message}")
    raise WorkflowParseError(message)


def parse_workflow_dict(data: dict[str, Any]) -> WorkflowSpec:
    """从已反序列化的字典构造并校验 `WorkflowSpec`。"""
    if not isinstance(data, dict):
        raise WorkflowParseError("工作流定义必须是对象（mapping）")
    try:
        spec = WorkflowSpec(**data)
    except Exception as exc:  # pydantic.ValidationError
        raise WorkflowParseError(f"工作流定义校验失败: {exc}") from exc
    validate_spec(spec)
    return spec


def parse_workflow_text(text: str, *, fmt: str | None = None) -> WorkflowSpec:
    """解析 YAML/JSON 文本为 `WorkflowSpec`。

    Args:
        text: 工作流定义文本。
        fmt: 强制指定 `yaml` 或 `json`；缺省自动探测。

    Raises:
        WorkflowParseError: 语法错误（带行号）或结构校验失败。
    """
    stripped = text.strip()
    if not stripped:
        raise WorkflowParseError("工作流定义内容为空")

    if fmt == "json" or (fmt is None and stripped.startswith("{")):
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise WorkflowParseError(
                f"JSON 语法错误: {exc.msg} (第 {exc.lineno} 行第 {exc.colno} 列)"
            ) from exc
        return parse_workflow_dict(data)

    try:
        node = yaml.compose(text)
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 1 if mark else None
        problem = getattr(exc, "problem", str(exc))
        _raise_with_line(f"YAML 语法错误: {problem}", line)
    if data is None:
        raise WorkflowParseError("工作流定义内容为空")
    if not isinstance(data, dict):
        _raise_with_line("工作流定义顶层必须是 mapping", _line_of(node))
    try:
        spec = WorkflowSpec(**data)
    except Exception as exc:
        raise WorkflowParseError(f"工作流定义校验失败: {exc}") from exc
    validate_spec(spec)
    return spec


def load_workflow_file(path: str | Path) -> WorkflowSpec:
    """从文件加载工作流定义（.json 按 JSON，其它按 YAML）。"""
    file_path = Path(path)
    if not file_path.exists():
        raise WorkflowParseError(f"工作流文件不存在: {file_path}")
    fmt = "json" if file_path.suffix.lower() == ".json" else "yaml"
    return parse_workflow_text(file_path.read_text(encoding="utf-8"), fmt=fmt)


def _step_edges(step: StepSpec, all_ids: set[str]) -> list[str]:
    """计算一个步骤的出边（仅指向已存在步骤或 END）。"""
    edges: list[str] = []
    if step.next:
        edges.append(step.next)
    if step.reject_target:
        edges.append(step.reject_target)
    if step.type == StepType.CONDITION:
        for key in ("on_true", "on_false"):
            target = step.params.get(key)
            if isinstance(target, str):
                edges.append(target)
    if step.type == StepType.PARALLEL:
        # 并行分支为内部子图，汇聚后回到主流程的 next（或顺序下一跳）
        pass
    return [edge for edge in edges if edge in all_ids]


def _collect_ids(spec: WorkflowSpec) -> set[str]:
    ids = {step.id for step in spec.steps}
    for step in spec.steps:
        for branch in step.branches:
            ids.update(sub.id for sub in branch.steps)
    return ids


def validate_spec(spec: WorkflowSpec) -> None:
    """校验步骤引用合法性并检测循环依赖。

    Raises:
        WorkflowParseError: 引用了不存在的步骤，或存在循环依赖。
    """
    all_ids = _collect_ids(spec)
    main_ids = {step.id for step in spec.steps}

    if spec.start_step and spec.start_step not in main_ids:
        raise WorkflowParseError(f"start_step 引用了不存在的步骤: {spec.start_step}")

    for step in spec.steps:
        _validate_step_refs(step, all_ids, scope="主流程")
        for branch in step.branches:
            for sub in branch.steps:
                _validate_step_refs(sub, all_ids, scope=f"分支 {branch.id}")

    _detect_cycles(spec, all_ids)


def _validate_step_refs(step: StepSpec, all_ids: set[str], *, scope: str) -> None:
    """校验单步的类型专属必填项与跳转引用。"""
    for target_field in ("next", "reject_target"):
        target = getattr(step, target_field)
        if target and target != END_STEP and target not in all_ids:
            raise WorkflowParseError(
                f"{scope}步骤 {step.id} 的 {target_field} 引用了不存在的步骤: {target}"
            )
    if step.type == StepType.CONDITION:
        if not step.expression:
            raise WorkflowParseError(f"condition 步骤 {step.id} 缺少 expression")
        for key in ("on_true", "on_false"):
            target = step.params.get(key)
            if isinstance(target, str) and target not in all_ids and target != END_STEP:
                raise WorkflowParseError(
                    f"condition 步骤 {step.id} 的 {key} 引用了不存在的步骤: {target}"
                )
    if step.type == StepType.PARALLEL and not step.branches:
        raise WorkflowParseError(f"parallel 步骤 {step.id} 缺少 branches")
    if step.type == StepType.TOOL:
        if not step.params.get("tool") and not step.params.get("url"):
            raise WorkflowParseError(
                f"tool 步骤 {step.id} 需提供 params.tool 或 params.url"
            )
    if step.type == StepType.APPROVAL:
        pass  # approval 步骤无强制参数
    if step.type == StepType.LLM:
        if not step.params.get("messages") and not step.params.get("prompt"):
            raise WorkflowParseError(
                f"llm 步骤 {step.id} 需提供 params.prompt 或 params.messages"
            )
    if step.type == StepType.AGENT:
        if not step.params.get("task"):
            raise WorkflowParseError(f"agent 步骤 {step.id} 需提供 params.task")


def _build_adjacency(spec: WorkflowSpec, all_ids: set[str]) -> dict[str, list[str]]:
    """构建跳转邻接表（显式 next / reject_target / condition 分支；缺省顺序推进）。"""
    adjacency: dict[str, list[str]] = {step.id: [] for step in spec.steps}
    main_steps = spec.steps
    for index, step in enumerate(main_steps):
        targets = _step_edges(step, all_ids)
        if not targets and index + 1 < len(main_steps):
            targets = [main_steps[index + 1].id]
        adjacency[step.id] = sorted(set(targets))
        for branch in step.branches:
            for sub_index, sub in enumerate(branch.steps):
                sub_targets = _step_edges(sub, all_ids)
                if not sub_targets and sub_index + 1 < len(branch.steps):
                    sub_targets = [branch.steps[sub_index + 1].id]
                adjacency[sub.id] = sorted(set(sub_targets))
                if sub.id not in adjacency:
                    adjacency[sub.id] = []
    for branch_owner in spec.steps:
        for branch in branch_owner.branches:
            if branch.steps:
                adjacency.setdefault(branch_owner.id, [])
    return adjacency


def _detect_cycles(spec: WorkflowSpec, all_ids: set[str]) -> None:
    """DFS 三色标记检测循环依赖。"""
    adjacency = _build_adjacency(spec, all_ids)
    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[str, int] = {node: WHITE for node in adjacency}
    stack: list[str] = []

    def dfs(node: str) -> None:
        color[node] = GRAY
        stack.append(node)
        for neighbour in adjacency.get(node, []):
            if neighbour not in color:
                continue
            if color[neighbour] == GRAY:
                cycle_start = stack.index(neighbour)
                cycle = " -> ".join([*stack[cycle_start:], neighbour])
                raise WorkflowParseError(f"检测到循环依赖: {cycle}")
            if color[neighbour] == WHITE:
                dfs(neighbour)
        stack.pop()
        color[node] = BLACK

    for node in list(adjacency):
        if color[node] == WHITE:
            dfs(node)


def resolve_next_step(spec: WorkflowSpec, step_id: str, explicit_next: str | None = None,
                      taken_branch: str | None = None) -> str | None:
    """计算步骤执行后的下一跳（考虑显式 next、分支决策与顺序推进）。

    Returns:
        下一跳步骤 ID；`END_STEP` / `None` 表示工作流结束。
    """
    step = spec.step_map().get(step_id)
    if explicit_next:
        return None if explicit_next == END_STEP else explicit_next
    if taken_branch:
        return None if taken_branch == END_STEP else taken_branch
    if step and step.next:
        return None if step.next == END_STEP else step.next
    ordered = [item.id for item in spec.steps]
    if step_id in ordered:
        idx = ordered.index(step_id)
        if idx + 1 < len(ordered):
            return ordered[idx + 1]
    return None


def topological_order(spec: WorkflowSpec) -> list[str]:
    """返回主流程步骤的拓扑顺序（基于显式依赖与顺序推进）。"""
    all_ids = _collect_ids(spec)
    adjacency = _build_adjacency(spec, all_ids)
    indegree = {step.id: 0 for step in spec.steps}
    for source, targets in adjacency.items():
        if source not in indegree:
            continue
        for target in targets:
            if target in indegree:
                indegree[target] += 1
    ready = [step.id for step in spec.steps if indegree[step.id] == 0]
    if not ready and spec.steps:
        ready = [spec.entry_step_id()] if spec.entry_step_id() in indegree else []
    order: list[str] = []
    while ready:
        node = ready.pop(0)
        if node in order:
            continue
        order.append(node)
        for target in adjacency.get(node, []):
            if target in indegree:
                indegree[target] -= 1
                if indegree[target] == 0:
                    ready.append(target)
    for step in spec.steps:
        if step.id not in order:
            order.append(step.id)
    return order


def branch_step_ids(spec: WorkflowSpec) -> set[str]:
    """返回所有属于并行分支内部的子步骤 ID。"""
    ids: set[str] = set()
    for step in spec.steps:
        for branch in step.branches:
            ids.update(sub.id for sub in branch.steps)
    return ids


__all__ = [
    "END_STEP",
    "WorkflowParseError",
    "BranchSpec",
    "load_workflow_file",
    "parse_workflow_dict",
    "parse_workflow_text",
    "resolve_next_step",
    "topological_order",
    "validate_spec",
    "branch_step_ids",
]
