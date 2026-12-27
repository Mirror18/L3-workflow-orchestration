"""P2 测试：DSL 解析、结构校验、循环依赖检测与带行号的语法错误。"""

from __future__ import annotations

from pathlib import Path

import pytest

from workflow_engine.models.workflow import StepType
from workflow_engine.parser.yaml_parser import (
    WorkflowParseError,
    branch_step_ids,
    load_workflow_file,
    parse_workflow_dict,
    parse_workflow_text,
    resolve_next_step,
    topological_order,
)

VALID_YAML = """
name: simple
version: "1"
steps:
  - id: s1
    type: llm
    params:
      prompt: "hello"
  - id: s2
    type: tool
    params:
      tool: echo
"""


def test_parse_valid_yaml() -> None:
    """合法 YAML 被正确解析为 WorkflowSpec。"""
    spec = parse_workflow_text(VALID_YAML)
    assert spec.name == "simple"
    assert len(spec.steps) == 2
    assert spec.steps[0].type == StepType.LLM
    assert spec.entry_step_id() == "s1"
    assert spec.step_map()["s2"].params["tool"] == "echo"


def test_parse_valid_json() -> None:
    """JSON 格式同样支持解析。"""
    text = '{"name": "j", "steps": [{"id": "a", "type": "tool", "params": {"tool": "echo"}}]}'
    spec = parse_workflow_text(text)
    assert spec.name == "j" and spec.steps[0].id == "a"


def test_yaml_syntax_error_reports_line() -> None:
    """YAML 语法错误指出行号与原因。"""
    bad = "name: x\nsteps:\n  - id: s1\n   type: llm\n"
    with pytest.raises(WorkflowParseError) as exc:
        parse_workflow_text(bad)
    assert "第 4 行" in str(exc.value)
    assert "YAML 语法错误" in str(exc.value)


def test_json_syntax_error_reports_line() -> None:
    """JSON 语法错误指出行号。"""
    with pytest.raises(WorkflowParseError) as exc:
        parse_workflow_text('{"name": "x",\n"steps": [}', fmt="json")
    assert "JSON 语法错误" in str(exc.value)
    assert "第 2 行" in str(exc.value)


def test_empty_definition_rejected() -> None:
    """空定义被拒绝。"""
    with pytest.raises(WorkflowParseError, match="内容为空"):
        parse_workflow_text("   \n  ")


@pytest.mark.parametrize(
    "data, keyword",
    [
        ({"name": "x", "steps": []}, "至少包含一个步骤"),
        ({"name": "x", "steps": [{"id": "s1", "type": "llm", "params": {"prompt": "p"}},
                                {"id": "s1", "type": "tool", "params": {"tool": "echo"}}]},
         "重复"),
        ({"name": "x", "steps": [{"id": "s1", "type": "unknown"}]}, "校验失败"),
        ({"name": "x", "steps": [{"id": "s1", "type": "llm"}]}, "params.prompt"),
        ({"name": "x", "steps": [{"id": "s1", "type": "agent"}]}, "params.task"),
        ({"name": "x", "steps": [{"id": "s1", "type": "tool"}]}, "params.tool"),
        ({"name": "x", "steps": [{"id": "s1", "type": "condition"}]}, "缺少 expression"),
        ({"name": "x", "steps": [{"id": "s1", "type": "parallel"}]}, "缺少 branches"),
        ({"name": "x", "steps": [{"id": "s1", "type": "tool", "params": {"tool": "echo"},
                                 "next": "missing"}]}, "不存在的步骤"),
        ({"name": "x", "start_step": "nope",
          "steps": [{"id": "s1", "type": "tool", "params": {"tool": "echo"}}]},
         "start_step"),
    ],
)
def test_invalid_structures_rejected(data: dict, keyword: str) -> None:
    """各种非法结构被明确拒绝并给出原因。"""
    with pytest.raises(WorkflowParseError) as exc:
        parse_workflow_dict(data)
    assert keyword in str(exc.value)


def test_cycle_detection_self_loop() -> None:
    """自环循环依赖被检测。"""
    data = {"name": "x", "steps": [
        {"id": "a", "type": "tool", "params": {"tool": "echo"}, "next": "a"}]}
    with pytest.raises(WorkflowParseError) as exc:
        parse_workflow_dict(data)
    assert "循环依赖" in str(exc.value)


def test_cycle_detection_two_nodes() -> None:
    """二元循环依赖被检测并指出环路径。"""
    data = {"name": "x", "steps": [
        {"id": "a", "type": "tool", "params": {"tool": "echo"}, "next": "b"},
        {"id": "b", "type": "tool", "params": {"tool": "echo"}, "next": "a"}]}
    with pytest.raises(WorkflowParseError) as exc:
        parse_workflow_dict(data)
    msg = str(exc.value)
    assert "循环依赖" in msg and "a -> b -> a" in msg


def test_condition_branch_target_validation() -> None:
    """condition 分支目标引用不存在步骤被拒绝。"""
    data = {"name": "x", "steps": [
        {"id": "c", "type": "condition", "expression": "1 == 1",
         "params": {"on_true": "missing", "on_false": "END"}}]}
    with pytest.raises(WorkflowParseError, match="on_true 引用了不存在的步骤"):
        parse_workflow_dict(data)


def test_conditional_dag_with_merge_is_valid() -> None:
    """带分支与汇聚的 DAG 合法。"""
    data = {"name": "branch", "steps": [
        {"id": "c", "type": "condition", "expression": "inputs.x > 1",
         "params": {"on_true": "t", "on_false": "f"}},
        {"id": "t", "type": "tool", "params": {"tool": "echo"}, "next": "m"},
        {"id": "f", "type": "tool", "params": {"tool": "echo"}, "next": "m"},
        {"id": "m", "type": "tool", "params": {"tool": "echo"}}]}
    spec = parse_workflow_dict(data)
    assert len(spec.steps) == 4


def test_parallel_branches_validated() -> None:
    """并行步骤分支内步骤引用与重复分支 id 校验。"""
    data = {"name": "p", "steps": [
        {"id": "par", "type": "parallel", "branches": [
            {"id": "b1", "steps": [{"id": "p1", "type": "tool",
                                    "params": {"tool": "echo"}}]},
            {"id": "b2", "steps": [{"id": "p2", "type": "tool",
                                    "params": {"tool": "echo"}}]}]}]}
    spec = parse_workflow_dict(data)
    assert branch_step_ids(spec) == {"p1", "p2"}

    dup = {"name": "p", "steps": [
        {"id": "par", "type": "parallel", "branches": [
            {"id": "b1", "steps": [{"id": "p1", "type": "tool",
                                    "params": {"tool": "echo"}}]},
            {"id": "b1", "steps": [{"id": "p2", "type": "tool",
                                    "params": {"tool": "echo"}}]}]}]}
    with pytest.raises(WorkflowParseError):
        parse_workflow_dict(dup)


def test_load_workflow_file_and_missing(tmp_path: Path) -> None:
    """从文件加载 YAML/JSON，文件不存在报错。"""
    yaml_file = tmp_path / "wf.yaml"
    yaml_file.write_text(VALID_YAML, encoding="utf-8")
    spec = load_workflow_file(yaml_file)
    assert spec.name == "simple"

    json_file = tmp_path / "wf.json"
    json_file.write_text('{"name": "jj", "steps": [{"id": "a", "type": "tool", '
                         '"params": {"tool": "echo"}}]}', encoding="utf-8")
    assert load_workflow_file(json_file).name == "jj"

    with pytest.raises(WorkflowParseError, match="不存在"):
        load_workflow_file(tmp_path / "missing.yaml")


def test_resolve_next_step_variants() -> None:
    """下一跳解析：显式 next、分支决策、顺序推进、END。"""
    spec = parse_workflow_text(VALID_YAML)
    assert resolve_next_step(spec, "s1") == "s2"
    assert resolve_next_step(spec, "s2") is None
    assert resolve_next_step(spec, "s1", explicit_next="END") is None
    assert resolve_next_step(spec, "s1", taken_branch="s2") == "s2"


def test_topological_order_linear() -> None:
    """线性工作流拓扑顺序与定义顺序一致。"""
    spec = parse_workflow_text(VALID_YAML)
    assert topological_order(spec) == ["s1", "s2"]
