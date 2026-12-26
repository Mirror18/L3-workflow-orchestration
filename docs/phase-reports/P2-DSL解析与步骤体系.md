# P2 阶段报告：工作流 DSL 解析、步骤体系与幂等机制

- **阶段**：P2（工作流 DSL 解析、步骤体系与幂等机制）
- **日期**：2026-12-27
- **状态**：✅ 已完成
- **测试结果**：`94 passed, 1 skipped`（累计）

---

## 1. 目标

1. **DSL 解析与校验** `parser/`：YAML/JSON 加载、变量引用转换、步骤引用校验与 DAG 循环依赖检测；
   错误的 YAML 必须被拒绝并指出行号/原因。
2. **安全表达式求值** `parser/expression.py`：受限安全 AST，禁止 `eval`，仅允许比较与逻辑运算。
3. **幂等管理器** `idempotency/manager.py`：幂等键生成（`run_id`+`step_id`+参数摘要）、
   状态管理（PENDING/COMPLETED/FAILED）、结果缓存防止重复副作用。
4. **步骤执行器基类与环境** `steps/base.py`：`StepContext`、`StepExecutor` 异步协议与注册表。
5. **四类具体步骤**：`llm`（L1）、`tool`（本地/HTTP + 幂等）、`agent`（L2）、`condition`（表达式跳转）。
6. **测试**：`test_parser.py`、`test_expression.py`、`test_idempotency.py`、`test_steps.py`。

---

## 2. 做了什么

### 2.1 新增文件

| 文件 | 职责 |
|---|---|
| `workflow_engine/parser/expression.py` | 受限 AST 求值器 `evaluate_expression` / `evaluate_condition` |
| `workflow_engine/parser/template.py` | `{{ path }}` 模板变量渲染（整值/插值/嵌套递归） |
| `workflow_engine/parser/yaml_parser.py` | YAML/JSON 解析、结构校验、循环依赖检测、下一跳解析、拓扑排序 |
| `workflow_engine/parser/__init__.py` | 解析包导出 |
| `workflow_engine/idempotency/manager.py` | `IdempotencyManager`：`make_key`/`acquire`/`commit`/`fail`/`execute_once` |
| `workflow_engine/steps/base.py` | `StepContext`、`StepExecutor` 协议、`StepExecutionError`、执行器注册表 |
| `workflow_engine/steps/llm_step.py` | 调用 L1 `/v1/chat/completions`（Bearer Key、`X-Trace-Id`、usage 解析） |
| `workflow_engine/steps/tool_step.py` | 本地工具（echo/now/add）与 HTTP 工具，挂载幂等拦截 |
| `workflow_engine/steps/agent_step.py` | 调用 L2 `/v1/runs`，透传 trace_id 与任务参数 |
| `workflow_engine/steps/condition_step.py` | 求值条件表达式并返回 `next_step`（on_true/on_false） |
| `workflow_engine/steps/__init__.py` | 注册全部内置执行器（幂等注册） |

### 2.2 关键设计

- **解析错误带行号**：YAML 使用 `yaml.YAMLError.problem_mark` 取行号；JSON 使用
  `JSONDecodeError.lineno`，统一以 `第 N 行: 原因` 形式抛 `WorkflowParseError`。
- **结构校验（`validate_spec`）**：
  - `next` / `reject_target` / condition 的 `on_true`/`on_false` 必须指向存在的步骤或 `END`；
  - `start_step` 必须存在；
  - 类型专属必填项：`llm` 需 prompt/messages、`agent` 需 task、`tool` 需 tool/url、
    `condition` 需 expression、`parallel` 需 branches。
- **循环依赖检测**：构建跳转邻接表（显式 next / reject_target / condition 分支，缺省顺序推进），
  DFS 三色标记，命中回边时输出环路径（`a -> b -> a`）。
- **表达式安全**：AST 白名单遍历，支持名字/属性/下标/比较/布尔/白名单函数；
  **显式禁止访问以 `_` 开头的私有属性**，无 `eval`/`exec`/推导式/lambda/关键字参数调用。
- **模板渲染**：字段值为纯 `{{ expr }}` 时返回原始对象（保留 dict/int 类型），
  内嵌插值才转字符串。
- **幂等语义**：`execute_once(key, operation)` 封装"抢占→执行→提交/失败"；
  键为 `COMPLETED` 直接返回缓存输出；`PENDING` 抛 `ConflictError`；`FAILED` 允许重试抢占。
- **tool 步骤幂等**：默认 `params.idempotent=true`，幂等键由 `run_id + step_id + args 摘要` 生成，
  可用 `step.idempotency_key` 模板（如 `{{ inputs.order_id }}`）覆盖；命中缓存时
  返回 `{"...output", "idempotency_hit": true}` 且不产生二次 HTTP/本地调用。
- **Trace 事件**：llm/agent/tool/condition 步骤在执行成功或失败时写入 `workflow_step` 事件，
  `attrs` 含 `run_id`/`step_id`/`step_type`/`attempt`，tool 附 `idempotency_hit` 与幂等键。

---

## 3. 遇到的问题与解决

### 问题 1：TraceWriter 方法名与调用点不一致
- **现象**：步骤执行器调用 `trace_writer.write_workflow_step(...)`，但
  `workflow_engine/trace.py` 中方法名为 `workflow_step` / `workflow_run` / `approval`，
  导致 12 个测试报 `AttributeError: 'TraceWriter' object has no attribute 'write_workflow_step'`。
- **解决**：统一改为 `write_workflow_run` / `write_workflow_step` / `write_approval`
  （与 `write_event` 命名一致），并同步更新 `tests/test_trace.py` 中的调用点。

### 问题 2：表达式可访问私有属性（安全漏洞）
- **现象**：`test_dangerous_expressions_blocked[().__class__.__bases__]` 失败——
  `_visit_Attribute` 通过 `getattr` 访问了 `__class__` 等私有属性，可继续构造对象逃逸。
- **解决**：`_visit_Attribute` 首先拒绝任何以 `_` 开头的属性名（抛 `ExpressionError`），
  同时保持变量/白名单函数访问正常。

### 问题 3：`StepSpec.type` 未知值报错信息不够明确
- **现象**：DSL 中出现 `type: unknown` 时，Pydantic 抛出的 ValidationError 文本较长。
- **解决**：`parse_workflow_dict` 统一捕获并包装为 `WorkflowParseError("工作流定义校验失败: ...")`，
  测试断言关键字 `校验失败` 即可命中。

### 问题 4：`BranchSpec`/`StepSpec` 递归解析（P1 遗留）
- **现象**：P2 解析并行分支时 `StepSpec.model_rebuild()` 必须已调用，否则 `branches` 解析失败。
- **解决**：P1 已在文件末尾补 `BranchSpec.model_rebuild()`，P2 直接复用，无需改动。

### 问题 5：`default_model` 配置缺失
- **现象**：LLM 步骤需要默认模型名，但 `Settings` 中无该字段。
- **解决**：`config.py` 增加 `default_model`（默认 `gpt-4o-mini`，env `AICODING_DEFAULT_MODEL`），
  `LLMStepExecutor` 优先取 `params.model`，缺省用 `settings.default_model`。

---

## 4. 验收对照

| P2 DoD | 结果 |
|---|---|
| 错误语法的 YAML 被拒绝并指出行号/原因 | ✅ `test_yaml_syntax_error_reports_line` / `test_json_syntax_error_reports_line` |
| 非法结构被明确拒绝（重复 id / 缺必填 / 悬空引用） | ✅ `test_invalid_structures_rejected`（10 组参数化） |
| 循环依赖检测 | ✅ 自环与二元环 detected，输出环路径 |
| 表达式安全求值（禁止 eval/注入） | ✅ `test_dangerous_expressions_blocked`（10 种注入全部拦截） |
| 幂等重复调用复用结果且无额外副作用 | ✅ `test_execute_once_caches_result_no_side_effect`（count == 1） |
| 四类步骤在 Stub 环境下可独立运行 | ✅ `test_steps.py` 13 项（MockTransport 拦截 L1/L2） |
| steps 不 import engine（单向依赖约束） | ✅ grep 确认无逆向依赖 |
