# L3 工作流编排 · 代码、文档与提交规范

> 架构约定见 `ARCHITECTURE.md`；边界范围见 `BOUNDARY.md`；层间契约见父仓库 `docs/integration.md`。

> **平台边界（2026-12-28）**：本规范仅约束本层原生契约与实现；外部统一入口、平台鉴权与入参/出参规范化由
> `api-gateway` 承担，内部地址与配置由 Nacos 下发。本层可整体替换为 GitHub 同类项目，替换约束见
> [`docs/layer-replacement-guide.md`](../docs/layer-replacement-guide.md)。

---

## 1. 代码规范

- **运行环境**：Python 3.12+，UTF-8 编码，4 空格缩进，单行不超过 100 字符；所有源文件首行启用：
  ```python
  from __future__ import annotations
  ```
- **类型标注**：所有公共类、函数、接口必须显式标注参数类型与返回值类型；核心数据结构使用 `pydantic.BaseModel` 或 Python `dataclass`。
- **docstring 规范**：每个模块首行需包含清晰的中文职责说明；公共函数应写明输入、输出、异常类型以及副作用（如写数据库、落盘 Trace、发起网络请求）。
- **命名规范**：
  - 模块与函数：`snake_case`
  - 类与异常：`PascalCase`
  - 常量与枚举值：`UPPER_SNAKE_CASE`
  - 私有内部方法与变量：前缀 `_`
- **无隐式全局状态**：Store、Service、Executor、TraceWriter 均作为依赖显式注入；严禁在模块级别创建带连接池或文件句柄的单例。
- **外部依赖白名单**：
  - 允许运行期依赖：`fastapi`, `uvicorn`, `httpx`, `pydantic`, `pyyaml`, `croniter`, `asyncpg`（SQLite 已退役，运行库统一 PostgreSQL）。
  - **严禁引入高层重型工作流/Agent 框架**：严禁引入 LangChain / LangGraph / Temporal / Prefect / Airflow / Celery。L3 的核心机制（Durable、状态机、重试、审批）必须自行构建以保证极简与透明度。
- **错误处理规范**：
  - 统一 HTTP 错误结构：`{"error": {"message": str, "type": str, "code": str}}`；
  - 引擎内部严禁裸吞异常（所有异常必须记录在 `step_runs.error`、`workflow_runs.error` 或输出日志/Trace）；
  - 区分可重试异常（如网络超时）与不可重试异常（如语法校验错误、配置缺失），指导重试调度。
- **时间与 ID 格式**：
  - 时间戳：统一 ISO 8601 UTC 字符串 `YYYY-MM-DDTHH:MM:SSZ`。
  - ID 规范：`run_id` = `run_<16hex>`，`step_run_id` = `sr_<16hex>`，`trace_id` = `tr_<16hex>`，`span_id` = `sp_<16hex>`，`idem_<...>` 为幂等键前缀。

---

## 2. 测试规范

- **运行命令**：在项目根目录运行 `.venv/bin/python -m pytest -q`。
- **测试目录结构**：
  - `tests/test_parser.py`：DSL 解析、语法校验、有向无环图循环依赖检测；
  - `tests/test_store.py`：存储层（PostgreSQL 测试 schema）的增删改查、事务与并发更新测试；
  - `tests/test_state_machine.py`：状态转换与非法状态拦截；
  - `tests/test_steps.py`：各个步骤执行器的单测（Stub 模式测试 LLM、Tool、Agent 调用）；
  - `tests/test_durable_recovery.py`：**核心验收单测**，模拟在第 N 步抛出异常或进程中断后恢复，验证断点续跑与已完成步骤不重跑；
  - `tests/test_idempotency.py`：**核心验收单测**，验证并发重试和中断重试时工具调用的幂等拦截；
  - `tests/test_approval.py`：**核心验收单测**，验证挂起（Suspend）、唤醒（Resume）、Approve 与 Reject 分支跳转；
  - `tests/test_api.py`：FastAPI 接口层测试（TestClient 覆盖状态码与数据契约）；
  - `tests/test_scheduler.py`：Cron 表达式解析与定时触发调度；
  - `tests/test_e2e_integration.py`：端到端工作流闭环验证。
- **测试隔离与可重复性**：
  - 单测使用 PostgreSQL 测试 schema（`tests/conftest.py` 提供 fixture），需本地基础设施已启动；
  - 提供带环境变量检查的可选 PostgreSQL 测试（本地起 PostgreSQL 容器时执行真实 Durable 验收）；
  - 所有 HTTP 外部依赖（L1/L2）在单元测试中必须使用 `httpx.MockTransport` 或 stub 服务，严禁在 CI/单测中打真实公网。

---

## 3. 文档与 Diátaxis 规范

- 全部采用中文书写，符合 Diátaxis 知识库理念：
  - **Tutorials（教程）**：`docs/tutorials/` 快速上手端到端运行第一个工作流；
  - **How-to Guides（操作指南）**：`docs/how-to/` 如何编写 YAML 工作流、如何配置审批步骤、如何接入自建工具；
  - **Reference（技术参考）**：`docs/workflow-spec.md`（DSL 规范）、`docs/config.example.toml`、API 端点参考；
  - **Explanation（原理解释）**：`docs/state-machine.md`（状态机理论）、`docs/persistence.md`（Durable 机制）、`docs/idempotency.md`（幂等控制）。
- **技术记录规范**：
  - `findings.md` 仅记录实测命令、性能数据与技术事实（带时间戳）；
  - `task_plan.md` 记录各阶段任务与明确验收标准；
  - `progress.md` 记录当前执行状态。

---

## 4. 阶段完成定义（DoD）

| 阶段 | 交付物清单 | 验收标准（DoD） |
|---|---|---|
| **P0: 架构与项目骨架** | `ARCHITECTURE.md`、`CONVENTIONS.md`、`task_plan.md`、`findings.md`、`progress.md`、`requirements.txt`、`pyproject.toml`、`docs/README.md` | 子仓库结构就绪，环境安装通过，基础规划文档齐全 |
| **P1: 基础设施与存储层** | `config.py`、`models/`、`trace.py`、`store/base.py`、`store/postgres.py`、基础数据表初始化与迁移 | Store 单元测试全绿；支持工作流元数据与运行状态存取；Trace JSONL 追加符合标准 |
| **P2: DSL 引擎与步骤体系** | `parser/yaml_parser.py`、`parser/expression.py`、`idempotency/manager.py`、`steps/` 各类执行器 | DSL 解析成功，循环依赖被识别拦截；表达式求值安全无漏洞；LLM/Tool/Agent 步骤单测全绿；幂等拦截有效 |
| **P3: 核心状态机与审批流** | `engine/state_machine.py`、`engine/executor.py`、`engine/service.py`、`steps/approval_step.py` | 串行执行完整走通；`approval` 步骤触发自动挂起；提交 approve/reject 驱动后续流转；失败步骤按策略重试 |
| **P4: Durable 恢复与并行** | `engine/recovery.py`、`steps/parallel_step.py`、恢复测试套件 | 进程中断崩溃后，`resume` 成功从断点步骤继续，已完成步骤绝不重复执行；`parallel` 分支并发执行与汇聚正常 |
| **P5: API、CLI 与定时调度** | `api/` 全量端点、`cli.py`（wf run/serve/resume/approve/export）、`scheduler/cron.py` | 8300 端口提供完整 API；CLI 命令流畅运行；cron 表达式定时触发有效；运行详情与导出正常 |
| **P6: 综合验收与设计文档** | 4 篇设计文档完成、`docs/project_report.md`、端到端与 L1/L2 联调集成测试 | 满足 `BOUNDARY.md` 全部 7 项验收标准；全量测试无失败；Trace 链路可串接 |
