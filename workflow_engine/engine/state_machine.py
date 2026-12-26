"""状态机守卫：严格定义工作流与步骤的状态转换矩阵，非法流转抛异常。"""

from __future__ import annotations

from workflow_engine.models.execution import RunStatus, StepStatus

RUN_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.PENDING: frozenset({
        RunStatus.PENDING, RunStatus.RUNNING, RunStatus.CANCELLED,
    }),
    RunStatus.RUNNING: frozenset({
        RunStatus.RUNNING, RunStatus.SUSPENDED, RunStatus.COMPLETED,
        RunStatus.FAILED, RunStatus.CANCELLED,
    }),
    RunStatus.SUSPENDED: frozenset({
        RunStatus.SUSPENDED, RunStatus.RUNNING, RunStatus.FAILED, RunStatus.CANCELLED,
    }),
    RunStatus.COMPLETED: frozenset({RunStatus.COMPLETED}),
    RunStatus.FAILED: frozenset({RunStatus.FAILED, RunStatus.RUNNING}),
    RunStatus.CANCELLED: frozenset({RunStatus.CANCELLED}),
}

STEP_TRANSITIONS: dict[StepStatus, frozenset[StepStatus]] = {
    StepStatus.PENDING: frozenset({
        StepStatus.PENDING, StepStatus.RUNNING, StepStatus.SKIPPED,
    }),
    StepStatus.RUNNING: frozenset({
        StepStatus.RUNNING, StepStatus.COMPLETED, StepStatus.FAILED,
        StepStatus.WAITING_APPROVAL, StepStatus.SKIPPED, StepStatus.REJECTED,
    }),
    StepStatus.WAITING_APPROVAL: frozenset({
        StepStatus.WAITING_APPROVAL, StepStatus.COMPLETED, StepStatus.REJECTED,
        StepStatus.FAILED,
    }),
    StepStatus.COMPLETED: frozenset({StepStatus.COMPLETED}),
    StepStatus.FAILED: frozenset({StepStatus.FAILED, StepStatus.RUNNING}),
    StepStatus.REJECTED: frozenset({StepStatus.REJECTED}),
    StepStatus.SKIPPED: frozenset({StepStatus.SKIPPED}),
}

TERMINAL_RUN_STATUSES = frozenset({
    RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED,
})

TERMINAL_STEP_STATUSES = frozenset({
    StepStatus.COMPLETED, StepStatus.REJECTED, StepStatus.SKIPPED,
})


class InvalidStateTransitionError(ValueError):
    """非法状态转换：状态机守卫拒绝该流转。"""

    def __init__(self, entity: str, current: str, target: str) -> None:
        super().__init__(f"非法状态转换 [{entity}]: {current} -> {target}")
        self.entity = entity
        self.current = current
        self.target = target


def _coerce(status: str | RunStatus | StepStatus, enum_cls: type) -> object:
    if isinstance(status, enum_cls):
        return status
    try:
        return enum_cls(status)
    except ValueError as exc:
        raise InvalidStateTransitionError(enum_cls.__name__, str(status), "?") from exc


def can_transition_run(current: RunStatus | str, target: RunStatus | str) -> bool:
    """判断工作流状态转换是否合法。"""
    current_status = _coerce(current, RunStatus)
    target_status = _coerce(target, RunStatus)
    return target_status in RUN_TRANSITIONS[current_status]


def can_transition_step(current: StepStatus | str, target: StepStatus | str) -> bool:
    """判断步骤状态转换是否合法。"""
    current_status = _coerce(current, StepStatus)
    target_status = _coerce(target, StepStatus)
    return target_status in STEP_TRANSITIONS[current_status]


def assert_run_transition(current: RunStatus | str, target: RunStatus | str) -> None:
    """校验工作流状态转换，非法时抛 `InvalidStateTransitionError`。"""
    if not can_transition_run(current, target):
        raise InvalidStateTransitionError("WorkflowRun", str(current), str(target))


def assert_step_transition(current: StepStatus | str, target: StepStatus | str) -> None:
    """校验步骤状态转换，非法时抛 `InvalidStateTransitionError`。"""
    if not can_transition_step(current, target):
        raise InvalidStateTransitionError("StepRun", str(current), str(target))


def is_terminal_run(status: RunStatus | str) -> bool:
    """判断工作流是否已进入终态。"""
    return _coerce(status, RunStatus) in TERMINAL_RUN_STATUSES


def is_terminal_step(status: StepStatus | str) -> bool:
    """判断步骤是否已进入终态。"""
    return _coerce(status, StepStatus) in TERMINAL_STEP_STATUSES


def transition_run(run: object, target: RunStatus | str) -> None:
    """在原地校验并应用工作流状态转换（`run.status` 将被更新）。"""
    current = getattr(run, "status")
    assert_run_transition(current, target)
    setattr(run, "status", _coerce(target, RunStatus))


def transition_step(step_run: object, target: StepStatus | str) -> None:
    """在原地校验并应用步骤状态转换（`step_run.status` 将被更新）。"""
    current = getattr(step_run, "status")
    assert_step_transition(current, target)
    setattr(step_run, "status", _coerce(target, StepStatus))


__all__ = [
    "RUN_TRANSITIONS",
    "STEP_TRANSITIONS",
    "TERMINAL_RUN_STATUSES",
    "TERMINAL_STEP_STATUSES",
    "InvalidStateTransitionError",
    "assert_run_transition",
    "assert_step_transition",
    "can_transition_run",
    "can_transition_step",
    "is_terminal_run",
    "is_terminal_step",
    "transition_run",
    "transition_step",
]
