"""引擎包：状态机、执行驱动器与服务门面。"""

from __future__ import annotations

from workflow_engine.engine.executor import WorkflowExecutor
from workflow_engine.engine.service import WorkflowService
from workflow_engine.engine.state_machine import (
    RUN_TRANSITIONS,
    STEP_TRANSITIONS,
    InvalidStateTransitionError,
    assert_run_transition,
    assert_step_transition,
    can_transition_run,
    can_transition_step,
    is_terminal_run,
    is_terminal_step,
)

__all__ = [
    "RUN_TRANSITIONS",
    "STEP_TRANSITIONS",
    "InvalidStateTransitionError",
    "WorkflowExecutor",
    "WorkflowService",
    "assert_run_transition",
    "assert_step_transition",
    "can_transition_run",
    "can_transition_step",
    "is_terminal_run",
    "is_terminal_step",
]
