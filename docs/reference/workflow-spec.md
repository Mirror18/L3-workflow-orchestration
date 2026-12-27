# 工作流定义 DSL 规范手册（YAML / JSON）

> 实现：`workflow_engine/parser/yaml_parser.py`、`workflow_engine/models/workflow.py`。
> 解析器对未知字段使用 `extra="forbid"`，任何拼写错误的字段都会导致校验失败。

---

## 1. 顶层结构

```yaml
name: string            # 必填，工作流名称
version: "1"            # 可选，默认 "1"
description: string     # 可选
id: wf_xxx              # 可选，缺省由服务生成 wf_<8hex>
start_step: step_id     # 可选，缺省取 steps 第一个
metadata: {}            # 可选，任意附加信息
steps:                  # 必填，至少一个步骤
  - ...
```

JSON 形式等价，顶层也可用 `{"yaml": "..."}` 通过 `POST /v1/workflows` 直接提交 YAML 文本。

---

## 2. 步骤公共字段

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | string | ✅ | 工作流内唯一；不可为空 |
| `type` | enum | ✅ | `llm` `agent` `tool` `approval` `condition` `parallel` |
| `name` | string | | 可读名称 |
| `description` | string | | 步骤说明 |
| `params` | object | | 类型专属参数（见 §3） |
| `input` | object | | 输入映射，支持 `{{ 模板 }}` |
| `next` | string | | 显式下一跳步骤 ID；`"END"` 表示结束 |
| `reject_target` | string | | 审批 reject 时的跳转目标 |
| `expression` | string | | `condition` 步骤的条件表达式 |
| `branches` | list | | `parallel` 步骤的分支定义 |
| `retry` | object | | 重试策略（见 §4） |
| `timeout_seconds` | number | | 步骤超时（>0）；超时按可重试处理 |
| `idempotency_key` | string | | 自定义幂等键模板（支持 `{{ }}`） |

**缺省推进规则**：步骤未设置 `next` 且不是 `condition`/`parallel` 时，
按 `steps` 声明顺序推进到下一个步骤；最后一个步骤执行后结束。

---

## 3. 步骤类型与专属参数（`params`）

### 3.1 `llm` —— 调用 L1 模型网关

```yaml
- id: ask
  type: llm
  params:
    model: qwen3-0.6b           # 缺省取 settings.default_model（默认 qwen3-0.6b）
    system: "你是金融助手"        # 可选，自动构造 system message
    prompt: "问题: {{ inputs.q }}"   # 与 messages 二选一
    messages:                     # 可选，OpenAI 兼容消息列表
      - {role: user, content: "你好"}
    temperature: 0.2              # 可选
    top_p: 0.9                    # 可选
    max_tokens: 512               # 可选
```

- 必填：`prompt` 或 `messages`；
- 调用 `POST {AICODING_GATEWAY_URL}/chat/completions`，携带 `Authorization: Bearer <key>` 与 `X-Trace-Id`；
- 输出：`{"content", "model", "usage", "raw"}`。

### 3.2 `agent` —— 调用 L2 Agent 运行时

```yaml
- id: research
  type: agent
  params:
    task: "调研 {{ inputs.topic }}"
    model: qwen3-0.6b            # 可选
    tools_allow: [web_search]    # 可选
    tools_deny: [shell]          # 可选
    max_turns: 5                 # 可选
```

- 必填：`task`；
- 调用 `POST {AICODING_AGENT_URL}/v1/runs`（`agent_url` 已带 `/v1` 时不重复拼接），透传 `trace_id`；
- 输出：`{"run_id", "status", "final_answer", "tool_calls", "usage", "trace_id", "raw"}`。

### 3.3 `tool` —— 本地 / HTTP 工具（带幂等）

```yaml
# 本地内置工具
- id: calc
  type: tool
  params: {tool: add, args: {a: 2, b: 3}}

# HTTP 工具
- id: create_order
  type: tool
  idempotency_key: "{{ inputs.order_id }}"   # 可选自定义幂等键
  params:
    url: "http://tool.internal/orders"
    method: POST                # 默认 POST；GET 时 args 作为 query
    headers: {X-Custom: "1"}
    args: {sku: A1, qty: 2}
    idempotent: true            # 默认 true；false 则跳过幂等
```

- 必填：`params.tool` 或 `params.url`（二者其一）；
- 内置本地工具：`echo`（回显 args）、`now`（当前 UTC 时间）、`add`（`a+b`）；
- 幂等键：`idem_<run_id>_<step_id>_<sha256(args)[:12]>` 或 `idempotency_key` 模板；
- 输出：工具返回的 dict（命中缓存时追加 `"idempotency_hit": true`）。

### 3.4 `approval` —— 人工审批（HITL）

```yaml
- id: gate
  type: approval
  name: 发布审批
  reject_target: rollback      # reject 时跳转；缺省则运行 FAILED
  params:
    title: "确认发布 v{{ inputs.version }}"
    prompt: "请确认是否继续"
    payload: {version: "v1"}   # 可选，随审批请求记录
```

- 无必填参数；
- 执行后步骤为 `WAITING_APPROVAL`、运行 `SUSPENDED`，创建 `ApprovalRequest`；
- `approve` → 步骤 `COMPLETED`、按 `next`/顺序推进；
- `reject` → 步骤 `REJECTED`、跳 `reject_target`；无 `reject_target` 时运行 `FAILED`。

### 3.5 `condition` —— 条件分支

```yaml
- id: judge
  type: condition
  expression: "steps.ask.output.score >= 80 and inputs.strict"
  params:
    on_true: publish
    on_false: review
```

- 必填：`expression`（或 `params.expression`）；
- `on_true` / `on_false` 必须指向存在的步骤 ID 或 `"END"`；
- 输出：`{"result": bool, "expression": str, "branch": "true"|"false"}`，
  并以 `next_step` 驱动跳转。

**表达式语法（受限 AST，禁止 eval）**：

- 变量访问：`steps.<id>.output.<key>`、`inputs.<key>`、`run.run_id`
- 属性/下标：`a.b`、`items[0]`、`flags["x"]`
- 比较：`== != < <= > >= in not in is is not`
- 逻辑：`and or not`，三元：`'high' if x > 80 else 'low'`
- 算术：`+ - * / %`
- 白名单函数：`len min max abs round str int float bool sum any all`
- **禁止**：任何以 `_` 开头的属性、`eval/exec/open/globals/compile`、lambda、推导式、
  关键字参数调用、f-string 以外的方法调用（属性访问仅限数据读取）。
- 上限：2000 字符。

### 3.6 `parallel` —— 并行分支

```yaml
- id: research
  type: parallel
  branches:
    - id: b_web
      steps:
        - id: web_search
          type: tool
          params: {tool: search, args: {q: web}}
        - id: web_rank
          type: tool
          params: {tool: rank, args: {}}
    - id: b_docs
      steps:
        - id: doc_search
          type: tool
          params: {tool: search, args: {q: docs}}
```

- 必填：`branches`（至少一个），分支 `id` 不可重复，每个分支至少一个步骤；
- 分支内步骤**按声明顺序**执行；多分支由 `asyncio.gather` 并发；
- 分支内步骤在 `step_runs` 中以 `{branch_id}.{step_id}` 独立落库；
- 输出：`{"branches": {bid: {status, output|error}}, "merged": {"b.step": {...}}, "branch_count": n}`；
- 任一分支失败 → 并行步骤失败（错误信息含失败分支 id）。

---

## 4. 重试策略（`retry`）

```yaml
retry:
  max_retries: 2          # 默认 0（不重试）；总尝试次数 = max_retries + 1
  backoff: fixed          # fixed | exponential，默认 fixed
  backoff_seconds: 1.0    # 初始退避秒数，默认 1.0
  max_backoff_seconds: 30 # 退避上限，默认 30
```

- `fixed`：每次等待 `backoff_seconds`；
- `exponential`：第 n 次重试等待 `backoff_seconds * 2^(n-1)`，被 `max_backoff_seconds` 截断；
- 不可重试错误（4xx、`NonRetryableStepError`、语法/配置错误）**不消耗重试次数**，立即失败；
- 可用 `AICODING_RETRY_BACKOFF_SECONDS` 设置默认退避（测试置 0 加速）；
- 重试复用同一条 `step_runs` 记录，`attempt` 递增。

---

## 5. 模板变量

`params` 与 `input` 的值支持模板渲染：

| 写法 | 结果 |
|---|---|
| `"{{ steps.ask.output.content }}"` | 整值替换，保留原对象类型（dict/list/int） |
| `"问题: {{ inputs.q }}"` | 字符串内嵌插值（非字符串值转 `str`） |
| `{{ steps.s1.output }}` | 嵌套字典/列表递归渲染 |

可用根变量：`steps`（已完成步骤输出，键为步骤 id）、`inputs`（运行输入）、
`run`（`run_id`/`workflow_id`）、`params`（当前步骤参数）。

---

## 6. 校验与错误信息

| 错误类型 | 信息形态 | 示例 |
|---|---|---|
| YAML 语法错误 | `第 N 行: YAML 语法错误: <problem>` | 缩进错误 |
| JSON 语法错误 | `JSON 语法错误: <msg> (第 N 行第 M 列)` | 尾随逗号 |
| 结构校验失败 | `工作流定义校验失败: <pydantic 详情>` | 缺 `steps` / 类型非法 |
| 重复 ID | `工作流定义校验失败: ... 步骤 id 重复: s1` | 两个 `id: s1` |
| 悬空引用 | `步骤 a 的 next 引用了不存在的步骤: b` | `next: missing` |
| 循环依赖 | `检测到循环依赖: a -> b -> a` | 互相 next |
| 缺必填 | `llm 步骤 s1 需提供 params.prompt 或 params.messages` | 等 |

---

## 7. 完整示例

```yaml
name: order_approval_flow
version: "1"
description: 下单 → 审批 → 并行通知
start_step: create_order
steps:
  - id: create_order
    type: tool
    idempotency_key: "{{ inputs.order_id }}"
    params:
      url: "http://tool.internal/orders"
      args: {order_id: "{{ inputs.order_id }}", amount: "{{ inputs.amount }}"}
    retry: {max_retries: 2, backoff: exponential, backoff_seconds: 1}

  - id: judge_amount
    type: condition
    expression: "steps.create_order.output.amount > 1000"
    params: {on_true: gate, on_false: notify}

  - id: gate
    type: approval
    reject_target: rollback
    params:
      title: "大额订单需审批"
      prompt: "订单 {{ inputs.order_id }} 金额 {{ inputs.amount }}，是否放行?"

  - id: rollback
    type: tool
    next: END
    params: {tool: echo, args: {action: rollback}}

  - id: notify
    type: parallel
    next: END
    branches:
      - id: email
        steps:
          - {id: send_email, type: tool, params: {tool: echo, args: {channel: email}}}
      - id: sms
        steps:
          - {id: send_sms, type: tool, params: {tool: echo, args: {channel: sms}}}
```
