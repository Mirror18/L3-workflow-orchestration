-- L3 工作流编排引擎：工作流图模型关系化与运行时变量子表

-- 1. 工作流定义表瘦身
ALTER TABLE l3.workflows DROP COLUMN IF EXISTS spec_json;

-- 2. 工作流图步骤定义表 (DAG Nodes)
CREATE TABLE IF NOT EXISTS l3.workflow_nodes (
    node_id VARCHAR(64) PRIMARY KEY,
    workflow_id TEXT NOT NULL REFERENCES l3.workflows(id) ON DELETE CASCADE,
    node_name VARCHAR(128) NOT NULL,
    node_type VARCHAR(32) NOT NULL,
    model_name VARCHAR(128),
    prompt_template TEXT,
    action_target VARCHAR(256),
    timeout_seconds DOUBLE PRECISION NOT NULL DEFAULT 60.0,
    max_retries INT NOT NULL DEFAULT 3,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_workflow_node_name UNIQUE (workflow_id, node_name)
);
CREATE INDEX IF NOT EXISTS idx_workflow_nodes_wf ON l3.workflow_nodes(workflow_id);

-- 3. 工作流图分支流转边 (DAG Edges)
CREATE TABLE IF NOT EXISTS l3.workflow_edges (
    edge_id VARCHAR(64) PRIMARY KEY,
    workflow_id TEXT NOT NULL REFERENCES l3.workflows(id) ON DELETE CASCADE,
    source_node_id VARCHAR(64) NOT NULL REFERENCES l3.workflow_nodes(node_id) ON DELETE CASCADE,
    target_node_id VARCHAR(64) NOT NULL REFERENCES l3.workflow_nodes(node_id) ON DELETE CASCADE,
    condition_expr TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_workflow_edges_src ON l3.workflow_edges(source_node_id);

-- 4. 实例运行时上下文变量表 (替代 context_json 与冗余快照)
ALTER TABLE l3.workflow_runs 
  DROP COLUMN IF EXISTS context_json,
  DROP COLUMN IF EXISTS spec_json;

CREATE TABLE IF NOT EXISTS l3.workflow_run_variables (
    run_id TEXT NOT NULL REFERENCES l3.workflow_runs(run_id) ON DELETE CASCADE,
    var_key VARCHAR(128) NOT NULL,
    var_type VARCHAR(32) NOT NULL DEFAULT 'string',
    var_value TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (run_id, var_key)
);

-- 5. 步骤运行与审批平铺
ALTER TABLE l3.step_runs 
  DROP COLUMN IF EXISTS input_json,
  DROP COLUMN IF EXISTS output_json,
  ADD COLUMN IF NOT EXISTS input_summary TEXT,
  ADD COLUMN IF NOT EXISTS output_summary TEXT;

ALTER TABLE l3.approvals 
  DROP COLUMN IF EXISTS payload_json,
  ADD COLUMN IF NOT EXISTS action_code VARCHAR(64) NOT NULL DEFAULT 'approve',
  ADD COLUMN IF NOT EXISTS target_resource VARCHAR(256),
  ADD COLUMN IF NOT EXISTS reason TEXT;

ALTER TABLE l3.schedules 
  DROP COLUMN IF EXISTS input_json,
  ADD COLUMN IF NOT EXISTS target_workflow_args TEXT,
  ADD COLUMN IF NOT EXISTS schedule_tag VARCHAR(64);

ALTER TABLE l3.idempotency_records 
  DROP COLUMN IF EXISTS output_json,
  ADD COLUMN IF NOT EXISTS cached_response TEXT;
