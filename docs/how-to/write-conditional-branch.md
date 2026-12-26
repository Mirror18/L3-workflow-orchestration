# 如何编写多条件分支与动态跳转逻辑

> 目标：用 `condition` 步骤做条件分支，用显式 `next` 做固定跳转。

---

## 1. 条件步骤基本写法

```yaml
- id: judge
  type: condition
  expression: "steps.ask_llm.output.score >= 80"
  params:
    on_true: publish
    on_false: manual_review
```

- `expression` 必填；`on_true` / `on_false` 必须指向存在的步骤 ID 或 `"END"`；
- 执行结果写入输出 `{"result": bool, "branch": "true"|"false"}`，
  并以 `output.next_step` 驱动跳转；
- 不写 `on_true`/`on_false` 时退回步骤的 `next`。

---

## 2. 表达式语法（受限 AST，无 eval）

```yaml
# 数值比较 + 逻辑与
expression: "steps.score.output.value >= 80 and inputs.strict"

# 容器与成员判断
expression: "'urgent' in steps.classify.output.tags"

# 白名单函数
expression: "len(steps.collect.output.items) > 3"

# 三元表达式（返回字符串也是布尔真）
expression: "'high' if steps.judge.output.score > 90 else 'low'"

# 下标与属性
expression: "inputs.items[0].id == 1"
```

允许的运算：`== != < <= > >= in not in is is not and or not`、
`+ - * / %`、三元 `a if c else b`；
白名单函数：`len min max abs round str int float bool sum any all`。

**被禁止**（会抛表达式错误）：任何 `_` 开头的私有属性、`eval/exec/open/globals/compile`、
lambda、推导式、关键字参数调用。

---

## 3. 多分支（if-elif-else）的写法

DSL 的 `condition` 是二分（true/false），多路分支用**链式条件**表达：

```yaml
steps:
  - id: c1
    type: condition
    expression: "inputs.amount > 10000"
    params: {on_true: need_cfo, on_false: c2}

  - id: c2
    type: condition
    expression: "inputs.amount > 1000"
    params: {on_true: need_manager, on_false: auto_approve}

  - id: need_cfo
    type: approval
    next: done
    params: {title: "CFO 审批"}

  - id: need_manager
    type: approval
    next: done
    params: {title: "经理审批"}

  - id: auto_approve
    type: tool
    next: done
    params: {tool: echo, args: {auto: true}}

  - id: done
    type: tool
    params: {tool: echo, args: {finished: true}}
```

---

## 4. 固定跳转（`next`）与汇聚

```yaml
- id: step_a
  type: tool
  next: join          # 显式跳转
  params: {tool: echo, args: {}}

- id: skipped
  type: tool
  params: {tool: echo, args: {}}

- id: join
  type: tool
  params: {tool: echo, args: {}}
```

- 显式 `next` 优先于顺序推进；
- `next: END` 表示工作流终止（后续步骤不执行）；
- 多个分支可汇聚到同一个 `join` 步骤（跳转链遍历支持，见状态机文档）。

**校验规则**：`next` / `reject_target` / `on_true` / `on_false` 引用不存在的步骤
→ 解析期即报 `WorkflowParseError`；任何环（含自环）→ `检测到循环依赖: a -> b -> a`。
`END` 是保留字，不参与环检测。

---

## 5. 动态跳转（表达式决定目标）

需要运行时计算目标步骤时，用 `condition` 的表达式分支，或在 Python 侧注册自定义步骤
执行器（返回 `StepOutput(next_step=...)`）：

```python
from workflow_engine.models.execution import StepOutput
from workflow_engine.steps.base import register_executor
from workflow_engine.models.workflow import StepType

class RouterExecutor:
    async def execute(self, context):
        target = context.variables["inputs"].get("route") or "default"
        return StepOutput(output={"routed_to": target}, next_step=target)

register_executor(StepType.CONDITION, RouterExecutor)   # 替换或新增类型
```

---

## 6. 调试建议

```bash
# 用 --json 看每个步骤的输出与 next_step
wf run my_branch.yaml --input '{"amount": 5000}' --json
```

关注 `steps[].output_json` 与 `steps[].next_step` 字段；
条件表达式写错时运行会 `FAILED` 且 `error` 说明表达式错误原因。
