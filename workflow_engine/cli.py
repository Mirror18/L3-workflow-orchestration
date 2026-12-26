"""命令行界面 `wf`：check / run / serve / resume / approve / export / list。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from workflow_engine.config import Settings, load_settings
from workflow_engine.engine.service import WorkflowService
from workflow_engine.parser.yaml_parser import (
    WorkflowParseError,
    load_workflow_file,
)
from workflow_engine.store.base import NotFoundError


def _build_service(settings: Settings | None = None) -> WorkflowService:
    return WorkflowService(settings=settings or load_settings())


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


# ---------------------------------------------------------------- commands


async def cmd_check(args: argparse.Namespace) -> int:
    """环境检查：配置校验、Storage 可用性、Trace 目录与 L1/L2 可达性。"""
    import httpx

    try:
        settings = load_settings()
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 配置校验失败: {exc}", file=sys.stderr)
        return 1
    print(f"[OK] 配置加载成功: port={settings.port} db={'postgresql' if settings.is_postgres else 'sqlite'}")

    service = _build_service(settings)
    try:
        await service.initialize()
        health = await service.health()
        print(f"[OK] 存储初始化成功: {health['database']}")
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 存储初始化失败: {exc}", file=sys.stderr)
        return 1

    Path(settings.trace_dir).mkdir(parents=True, exist_ok=True)
    print(f"[OK] Trace 目录可用: {settings.trace_dir}")

    async with httpx.AsyncClient(timeout=3.0) as client:
        for name, url in (("L1 模型网关", f"{settings.gateway_url}/models"),
                          ("L2 Agent 运行时", f"{settings.agent_url}/healthz")):
            try:
                response = await client.get(url)
                ok = response.status_code < 500
                print(f"[{'OK' if ok else 'WARN'}] {name} 可达性: {url} -> "
                      f"{response.status_code}")
            except Exception as exc:  # noqa: BLE001
                print(f"[WARN] {name} 不可达（可用 mock 步骤独立运行）: {url} ({exc})")

    await service.close()
    print("环境检查完成。")
    return 0


async def cmd_run(args: argparse.Namespace) -> int:
    """本地运行工作流 YAML 文件并打印执行轨迹。"""
    settings = load_settings()
    try:
        spec = load_workflow_file(args.workflow)
    except WorkflowParseError as exc:
        print(f"[FAIL] 工作流解析失败: {exc}", file=sys.stderr)
        return 1

    service = _build_service(settings)
    try:
        await service.initialize()
        record = await service.register_workflow(spec)
        inputs: dict[str, Any] = {}
        if args.input:
            try:
                inputs = json.loads(args.input)
            except json.JSONDecodeError as exc:
                print(f"[FAIL] inputs 不是合法 JSON: {exc}", file=sys.stderr)
                return 1
        run = await service.start_run(record.id, inputs=inputs)
        detail = await service.run_detail(run.run_id)
        if args.json:
            _print_json(detail)
        else:
            _print_run_summary(detail)
        return 0 if run.status.value in {"COMPLETED", "SUSPENDED"} else 1
    finally:
        await service.close()


def cmd_serve(args: argparse.Namespace) -> int:
    """启动 HTTP API 服务（默认 127.0.0.1:8300）。

    说明：uvicorn 自带事件循环管理，必须在 `asyncio.run` 之外同步调用。
    """
    import uvicorn

    overrides: dict[str, Any] = {}
    if args.host:
        overrides["host"] = args.host
    if args.port:
        overrides["port"] = args.port
    settings = load_settings(**overrides)
    from workflow_engine.api.app import create_app

    app = create_app(settings, run_scheduler_loop=True)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info")
    return 0


async def cmd_resume(args: argparse.Namespace) -> int:
    """断点续跑指定运行实例。"""
    service = _build_service()
    try:
        await service.initialize()
        run = await service.resume(args.run_id)
        detail = await service.run_detail(run.run_id)
        if args.json:
            _print_json(detail)
        else:
            _print_run_summary(detail)
        return 0 if run.status.value in {"COMPLETED", "SUSPENDED"} else 1
    except NotFoundError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    finally:
        await service.close()


async def cmd_approve(args: argparse.Namespace) -> int:
    """命令行提交审批决策。"""
    service = _build_service()
    try:
        await service.initialize()
        run = await service.submit_approval(
            args.run_id, args.step_id, args.decision,
            comment=args.comment, approver=args.approver,
        )
        detail = await service.run_detail(run.run_id)
        if args.json:
            _print_json(detail)
        else:
            _print_run_summary(detail)
        return 0
    except (NotFoundError, ValueError) as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    finally:
        await service.close()


async def cmd_export(args: argparse.Namespace) -> int:
    """导出运行执行明细（JSON 或写入文件）。"""
    service = _build_service()
    try:
        await service.initialize()
        data = await service.export_run(args.run_id)
        text = json.dumps(data, ensure_ascii=False, indent=2, default=str)
        if args.output:
            Path(args.output).write_text(text, encoding="utf-8")
            print(f"[OK] 已导出到 {args.output}")
        else:
            print(text)
        return 0
    except NotFoundError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    finally:
        await service.close()


def _print_run_summary(detail: dict[str, Any]) -> None:
    """打印运行摘要（状态、步骤、待决审批）。"""
    run = detail["run"]
    print(f"run_id: {run['run_id']}  workflow: {run['workflow_id']}  "
          f"status: {run['status']}")
    if run.get("error"):
        print(f"error: {run['error']}")
    for step in detail["steps"]:
        print(f"  - [{step['status']:<16}] {step['step_id']} ({step['step_type']}) "
              f"attempt={step['attempt']} output={json.dumps(step['output_json'], ensure_ascii=False)}")
    if detail["pending_approvals"]:
        for approval in detail["pending_approvals"]:
            print(f"  ! 待审批 step={approval['step_id']} title={approval.get('title')} "
                  f"approval_id={approval['approval_id']}")


# ---------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    """构建 CLI 参数解析器。"""
    parser = argparse.ArgumentParser(prog="wf", description="L3 工作流编排命令行工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="环境检查（配置/存储/Trace/L1/L2 可达性）")
    p_check.set_defaults(func=cmd_check)

    p_run = sub.add_parser("run", help="本地运行工作流 YAML 文件")
    p_run.add_argument("workflow", help="工作流 YAML/JSON 文件路径")
    p_run.add_argument("--input", "-i", help="输入参数 JSON 字符串")
    p_run.add_argument("--json", action="store_true", help="输出完整 JSON 详情")
    p_run.set_defaults(func=cmd_run)

    p_serve = sub.add_parser("serve", help="启动 HTTP API 服务（默认 :8300）")
    p_serve.add_argument("--host", default=None, help="监听地址（默认 127.0.0.1）")
    p_serve.add_argument("--port", type=int, default=None, help="端口（默认 8300）")
    p_serve.set_defaults(func=cmd_serve)

    p_resume = sub.add_parser("resume", help="断点续跑指定运行实例")
    p_resume.add_argument("run_id", help="运行实例 ID")
    p_resume.add_argument("--json", action="store_true", help="输出完整 JSON 详情")
    p_resume.set_defaults(func=cmd_resume)

    p_approve = sub.add_parser("approve", help="提交人工审批决策")
    p_approve.add_argument("run_id", help="运行实例 ID")
    p_approve.add_argument("step_id", help="审批步骤 ID")
    p_approve.add_argument("--decision", required=True, choices=["approve", "reject"],
                           help="审批决策")
    p_approve.add_argument("--comment", default=None, help="审批备注")
    p_approve.add_argument("--approver", default=None, help="审批人")
    p_approve.add_argument("--json", action="store_true", help="输出完整 JSON 详情")
    p_approve.set_defaults(func=cmd_approve)

    p_export = sub.add_parser("export", help="导出运行执行明细")
    p_export.add_argument("run_id", help="运行实例 ID")
    p_export.add_argument("--output", "-o", default=None, help="写入文件路径")
    p_export.set_defaults(func=cmd_export)

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI 主入口：解析参数并执行对应异步命令。"""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            return args.func(args)  # 同步执行：uvicorn 自己管理事件循环
        return asyncio.run(args.func(args))
    except KeyboardInterrupt:  # pragma: no cover
        print("\n已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
