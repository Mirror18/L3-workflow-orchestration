-- L3 工作流编排 schema（Flyway 管理）
CREATE TABLE IF NOT EXISTS l3.workflows (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    spec_json JSONB NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS l3.workflow_runs (
    run_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    workflow_name TEXT,
    status TEXT NOT NULL,
    context_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    current_step TEXT,
    error TEXT,
    trace_id TEXT NOT NULL,
    spec_json JSONB,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS l3.step_runs (
    step_run_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    step_type TEXT NOT NULL,
    status TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    input_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    output_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    error TEXT,
    next_step TEXT,
    started_at TEXT,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_step_runs_run ON l3.step_runs(run_id);

CREATE TABLE IF NOT EXISTS l3.approvals (
    approval_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    title TEXT,
    prompt TEXT,
    payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    decision TEXT,
    comment TEXT,
    approver TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS l3.idempotency_records (
    idempotency_key TEXT PRIMARY KEY,
    run_id TEXT,
    step_id TEXT,
    status TEXT NOT NULL,
    output_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    error TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT
);

CREATE TABLE IF NOT EXISTS l3.schedules (
    schedule_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    cron_expr TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    input_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_run_at TEXT,
    next_run_at TEXT,
    created_at TEXT NOT NULL
);
