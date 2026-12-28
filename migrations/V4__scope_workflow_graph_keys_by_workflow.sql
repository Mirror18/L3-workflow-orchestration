-- 工作流图节点/分支/IO 主键按 workflow_id 作用域化：
-- 原 schema 以 node_id / branch_id 单独作主键，导致不同工作流出现同名步骤（如 L4 的 execute_profile）时
-- 注册第二个工作流触发 workflow_nodes_pkey 冲突。节点与 IO 的自然键应为 (workflow_id, node_id)。

-- 1) 节点主键改为 (workflow_id, node_id)
ALTER TABLE l3.workflow_node_io DROP CONSTRAINT IF EXISTS workflow_node_io_node_id_fkey;
ALTER TABLE l3.workflow_edges DROP CONSTRAINT IF EXISTS workflow_edges_source_node_id_fkey;
ALTER TABLE l3.workflow_nodes DROP CONSTRAINT IF EXISTS workflow_nodes_pkey;
ALTER TABLE l3.workflow_nodes ADD CONSTRAINT workflow_nodes_pkey PRIMARY KEY (workflow_id, node_id);

-- 2) 节点 IO 增加 workflow_id 并以其作用域化主键/外键
ALTER TABLE l3.workflow_node_io ADD COLUMN IF NOT EXISTS workflow_id TEXT;
UPDATE l3.workflow_node_io io
   SET workflow_id = n.workflow_id
  FROM l3.workflow_nodes n
 WHERE n.node_id = io.node_id AND io.workflow_id IS NULL;
ALTER TABLE l3.workflow_node_io ALTER COLUMN workflow_id SET NOT NULL;
ALTER TABLE l3.workflow_node_io DROP CONSTRAINT IF EXISTS workflow_node_io_pkey;
ALTER TABLE l3.workflow_node_io
    ADD CONSTRAINT workflow_node_io_pkey PRIMARY KEY (workflow_id, node_id, direction, item_key);
ALTER TABLE l3.workflow_node_io
    ADD CONSTRAINT workflow_node_io_workflow_node_fkey
    FOREIGN KEY (workflow_id, node_id) REFERENCES l3.workflow_nodes(workflow_id, node_id) ON DELETE CASCADE;

-- 3) 边表源节点外键改为复合键（目标节点仍允许动态跳转，不做 FK）
ALTER TABLE l3.workflow_edges
    ADD CONSTRAINT workflow_edges_source_workflow_node_fkey
    FOREIGN KEY (workflow_id, source_node_id) REFERENCES l3.workflow_nodes(workflow_id, node_id) ON DELETE CASCADE;

-- 4) 分支主键改为 (workflow_id, branch_id)
ALTER TABLE l3.workflow_node_branches DROP CONSTRAINT IF EXISTS workflow_node_branches_pkey;
ALTER TABLE l3.workflow_node_branches
    ADD CONSTRAINT workflow_node_branches_pkey PRIMARY KEY (workflow_id, branch_id);
