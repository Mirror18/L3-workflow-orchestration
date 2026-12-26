"""P3 测试：状态机合法/非法流转守卫。"""

from __future__ import annotations

import pytest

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
    transition_run,
    transition_step,
)
from workflow_engine.models.execution import (
    RunStatus,
    StepRun,
    StepStatus,
    WorkflowRun,
)


@pytest.mark.parametrize(
    "current, target",
    [
        (RunStatus.PENDING, RunStatus.RUNNING),
        (RunStatus.PENDING, RunStatus.CANCELLED),
        (RunStatus.RUNNING, RunStatus.COMPLETED),
        (RunStatus.RUNNING, RunStatus.SUSPENDED),
        (RunStatus.RUNNING, RunStatus.FAILED),
        (RunStatus.RUNNING, RunStatus.CANCELLED),
        (RunStatus.SUSPENDED, RunStatus.RUNNING),
        (RunStatus.SUSPENDED, RunStatus.FAILED),
        (RunStatus.FAILED, RunStatus.RUNNING),
        (RunStatus.COMPLETED, RunStatus.COMPLETED),
        (RunStatus.CANCELLED, RunStatus.CANCELLED),
    ],
)
def test_valid_run_transitions_allowed(current: RunStatus, target: RunStatus) -> None:
    """合法工作流状态流转通过校验。"""
    assert can_transition_run(current, target) is True
    assert_run_transition(current, target)


@pytest.mark.parametrize(
    "current, target",
    [
        (RunStatus.COMPLETED, RunStatus.RUNNING),
        (RunStatus.COMPLETED, RunStatus.FAILED),
        (RunStatus.COMPLETED, RunStatus.SUSPENDED),
        (RunStatus.CANCELLED, RunStatus.RUNNING),
        (RunStatus.PENDING, RunStatus.COMPLETED),
        (RunStatus.PENDING, RunStatus.SUSPENDED),
        (RunStatus.SUSPENDED, RunStatus.COMPLETED),
    ],
)
def test_invalid_run_transitions_rejected(current: RunStatus, target: RunStatus) -> None:
    """非法工作流状态流转抛 InvalidStateTransitionError。"""
    assert can_transition_run(current, target) is False
    with pytest.raises(InvalidStateTransitionError) as exc:
        assert_run_transition(current, target)
    assert current.value in str(exc.value) and target.value in str(exc.value)


@pytest.mark.parametrize(
    "current, target",
    [
        (StepStatus.PENDING, StepStatus.RUNNING),
        (StepStatus.PENDING, StepStatus.SKIPPED),
        (StepStatus.RUNNING, StepStatus.COMPLETED),
        (StepStatus.RUNNING, StepStatus.FAILED),
        (StepStatus.RUNNING, StepStatus.WAITING_APPROVAL),
        (StepStatus.WAITING_APPROVAL, StepStatus.COMPLETED),
        (StepStatus.WAITING_APPROVAL, StepStatus.REJECTED),
        (StepStatus.FAILED, StepStatus.RUNNING),
        (StepStatus.COMPLETED, StepStatus.COMPLETED),
    ],
)
def test_valid_step_transitions_allowed(current: StepStatus, target: StepStatus) -> None:
    """合法步骤状态流转通过校验。"""
    assert can_transition_step(current, target) is True
    assert_step_transition(current, target)


@pytest.mark.parametrize(
    "current, target",
    [
        (StepStatus.COMPLETED, StepStatus.RUNNING),
        (StepStatus.COMPLETED, StepStatus.FAILED),
        (StepStatus.REJECTED, StepStatus.COMPLETED),
        (StepStatus.SKIPPED, StepStatus.RUNNING),
        (StepStatus.WAITING_APPROVAL, StepStatus.RUNNING),
        (StepStatus.PENDING, StepStatus.COMPLETED),
        (StepStatus.PENDING, StepStatus.WAITING_APPROVAL),
    ],
)
def test_invalid_step_transitions_rejected(current: StepStatus, target: StepStatus) -> None:
    """非法步骤状态流转抛 InvalidStateTransitionError。"""
    assert can_transition_step(current, target) is False
    with pytest.raises(InvalidStateTransitionError):
        assert_step_transition(current, target)


def test_unknown_status_rejected() -> None:
    """未知状态字符串被拒绝。"""
    with pytest.raises(InvalidStateTransitionError):
        assert_run_transition("NOPE", RunStatus.RUNNING)
    with pytest.raises(InvalidStateTransitionError):
        assert_step_transition(StepStatus.RUNNING, "DONE")


def test_terminal_status_detection() -> None:
    """终态判定。"""
    assert is_terminal_run(RunStatus.COMPLETED) is True
    assert is_terminal_run(RunStatus.FAILED) is True
    assert is_terminal_run(RunStatus.RUNNING) is False
    assert is_terminal_step(StepStatus.COMPLETED) is True
    assert is_terminal_step(StepStatus.REJECTED) is True
    assert is_terminal_step(StepStatus.RUNNING) is False


def test_in_place_transition_helpers() -> None:
    """原地流转助手更新对象状态并拦截非法流转。"""
    run = WorkflowRun(workflow_id="wf")
    transition_run(run, RunStatus.RUNNING)
    assert run.status == RunStatus.RUNNING
    with pytest.raises(InvalidStateTransitionError):
        transition_run(run, RunStatus.PENDING)

    step = StepRun(run_id=run.run_id, step_id="s1", step_type="tool")
    transition_step(step, StepStatus.RUNNING)
    assert step.status == StepStatus.RUNNING
    transition_step(step, StepStatus.COMPLETED)
    with pytest.raises(InvalidStateTransitionError):
        transition_step(step, StepStatus.FAILED)


def test_transition_matrices_cover_all_states() -> None:
    """状态转换矩阵覆盖全部枚举值（无遗漏）。"""
    assert set(RUN_TRANSITIONS) == set(RunStatus)
    assert set(STEP_TRANSITIONS) == set(StepStatus)
