-- L3 关系化补全：工作流图节点细节、分支、参数键值表与审批明细

-- 1. 工作流主表补强类型列
ALTER TABLE l3.workflows
    ADD COLUMN IF NOT EXISTS description TEXT,
    ADD COLUMN IF NOT EXISTS start_step VARCHAR(64);

CREATE TABLE IF NOT EXISTS l3.workflow_metadata (
    workflow_id TEXT NOT NULL REFERENCES l3.workflows(id) ON DELETE CASCADE,
    meta_key VARCHAR(128) NOT NULL,
    meta_value TEXT,
    PRIMARY KEY (workflow_id, meta_key)
);

-- 2. 分支定义表（parallel 节点的分支容器）
CREATE TABLE IF NOT EXISTS l3.workflow_node_branches (
    branch_id VARCHAR(64) PRIMARY KEY,
    workflow_id TEXT NOT NULL REFERENCES l3.workflows(id) ON DELETE CASCADE,
    node_id VARCHAR(64) NOT NULL,
    branch_order INT NOT NULL DEFAULT 0,
    branch_name VARCHAR(128) NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_workflow_branches_node ON l3.workflow_node_branches(node_id);

-- 2b. 边表：目标节点可能尚未定义（模板化/动态跳转），因此不做 FK 强制
ALTER TABLE l3.workflow_edges DROP CONSTRAINT IF EXISTS workflow_edges_target_node_id_fkey;

-- 3. 节点表补齐 StepSpec 全字段
ALTER TABLE l3.workflow_nodes
    ADD COLUMN IF NOT EXISTS description TEXT,
    ADD COLUMN IF NOT EXISTS step_order INT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS next_step VARCHAR(64),
    ADD COLUMN IF NOT EXISTS reject_target VARCHAR(64),
    ADD COLUMN IF NOT EXISTS expression TEXT,
    ADD COLUMN IF NOT EXISTS retry_backoff VARCHAR(16) NOT NULL DEFAULT 'fixed',
    ADD COLUMN IF NOT EXISTS retry_backoff_seconds DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    ADD COLUMN IF NOT EXISTS retry_max_backoff_seconds DOUBLE PRECISION NOT NULL DEFAULT 30.0,
    ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(128),
    ADD COLUMN IF NOT EXISTS branch_id VARCHAR(64),
    ADD COLUMN IF NOT EXISTS branch_order INT NOT NULL DEFAULT 0;

-- 4. 节点参数/输入映射键值表（params + input，含强类型）
CREATE TABLE IF NOT EXISTS l3.workflow_node_io (
    node_id VARCHAR(64) NOT NULL REFERENCES l3.workflow_nodes(node_id) ON DELETE CASCADE,
    direction VARCHAR(16) NOT NULL, -- params | input
    item_key VARCHAR(128) NOT NULL,
    item_type VARCHAR(16) NOT NULL DEFAULT 'string',
    item_value TEXT,
    PRIMARY KEY (node_id, direction, item_key)
);

-- 5. 运行上下文变量表补齐类型（已存在 var_type），补索引
CREATE INDEX IF NOT EXISTS idx_workflow_run_vars_run ON l3.workflow_run_variables(run_id);

-- 6. 审批明细键值表（替代 payload_json）
CREATE TABLE IF NOT EXISTS l3.approval_payload_items (
    approval_id VARCHAR(64) NOT NULL REFERENCES l3.approvals(approval_id) ON DELETE CASCADE,
    item_key VARCHAR(128) NOT NULL,
    item_type VARCHAR(16) NOT NULL DEFAULT 'string',
    item_value TEXT,
    PRIMARY KEY (approval_id, item_key)
);
