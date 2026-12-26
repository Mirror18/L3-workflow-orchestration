"""步骤执行器注册：导入所有具体步骤实现并注册到类型映射表。"""

from __future__ import annotations

from workflow_engine.models.workflow import StepType
from workflow_engine.steps.agent_step import AgentStepExecutor
from workflow_engine.steps.approval_step import ApprovalStepExecutor
from workflow_engine.steps.base import (
    NonRetryableStepError,
    StepContext,
    StepExecutionError,
    StepExecutor,
    get_executor_class,
    register_executor,
    registered_types,
)
from workflow_engine.steps.condition_step import ConditionStepExecutor
from workflow_engine.steps.llm_step import LLMStepExecutor
from workflow_engine.steps.parallel_step import ParallelStepExecutor
from workflow_engine.steps.tool_step import ToolStepExecutor


def register_builtin_executors() -> None:
    """注册内置步骤执行器（幂等，可重复调用）。"""
    register_executor(StepType.LLM, LLMStepExecutor)
    register_executor(StepType.AGENT, AgentStepExecutor)
    register_executor(StepType.TOOL, ToolStepExecutor)
    register_executor(StepType.CONDITION, ConditionStepExecutor)
    register_executor(StepType.APPROVAL, ApprovalStepExecutor)
    register_executor(StepType.PARALLEL, ParallelStepExecutor)


register_builtin_executors()


__all__ = [
    "AgentStepExecutor",
    "ApprovalStepExecutor",
    "ConditionStepExecutor",
    "LLMStepExecutor",
    "ParallelStepExecutor",
    "NonRetryableStepError",
    "StepContext",
    "StepExecutionError",
    "StepExecutor",
    "ToolStepExecutor",
    "get_executor_class",
    "register_builtin_executors",
    "registered_types",
]
