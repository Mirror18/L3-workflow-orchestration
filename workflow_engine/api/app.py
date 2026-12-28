"""FastAPI 应用工厂：生命周期管理、/healthz、路由挂载与统一错误处理。"""

from __future__ import annotations

import asyncio
import logging
import os

import sys
from pathlib import Path

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from workflow_engine.api import approvals, errors, runs, schedules, workflows
from workflow_engine.config import Settings, load_settings
from workflow_engine.engine.service import WorkflowService
from workflow_engine.messaging import RabbitMQMessaging
from workflow_engine.scheduler.cron import CronScheduler

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, *,
               service: WorkflowService | None = None,
               scheduler: CronScheduler | None = None,
               run_scheduler_loop: bool = False) -> FastAPI:
    """创建 FastAPI 应用。

    Args:
        settings: 运行配置（缺省从环境变量加载）。
        service: 可选注入的 `WorkflowService`（测试用）。
        scheduler: 可选注入的 `CronScheduler`。
        run_scheduler_loop: 是否在 lifespan 中启动后台 cron 轮询任务。

    Returns:
        配置完成的 `FastAPI` 实例。
    """
    resolved_settings = settings or load_settings()
    messaging: RabbitMQMessaging | None = None
    if service is None and resolved_settings.mq_url:
        messaging = RabbitMQMessaging(resolved_settings.mq_url)
    app_service = service or WorkflowService(
        settings=resolved_settings, messaging=messaging
    )
    if scheduler is not None:
        app_scheduler = scheduler
    elif messaging is not None:
        app_scheduler = CronScheduler(
            app_service.store,
            enqueue=messaging.enqueue_schedule_job,
        )
    else:
        app_scheduler = CronScheduler(
            app_service.store,
            trigger=lambda wf_id, inputs: app_service.start_run(wf_id, inputs=inputs),
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await app_service.initialize()
        mq_start_task: asyncio.Task | None = None

        async def _handle_job(payload: dict[str, Any]) -> None:
            await app_service.start_run(
                payload["workflow_id"],
                inputs=payload.get("inputs") or {},
            )

        async def _start_messaging_resilient() -> None:
            # 建连失败不阻塞服务启动：后台重试并在健康检查中暴露 mq 状态
            while True:
                try:
                    await messaging.connect()  # type: ignore[union-attr]
                    await messaging.start_consumer(_handle_job)  # type: ignore[union-attr]
                    logger.info("RabbitMQ 已连接并启动定时任务队列消费者")
                    return
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "event=degrade component=rabbitmq reason=connect_failed action=retry_in_5s error=%s",
                        exc,
                    )
                    await asyncio.sleep(5)

        if messaging is not None:
            mq_start_task = asyncio.create_task(_start_messaging_resilient())
        if run_scheduler_loop:
            await app_scheduler.start()
        try:
            yield
        finally:
            if run_scheduler_loop:
                await app_scheduler.stop()
            if mq_start_task is not None:
                mq_start_task.cancel()
                try:
                    await mq_start_task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
            if messaging is not None:
                await messaging.close()
            if service is None:
                await app_service.close()

    _root = str(Path(__file__).resolve().parents[3])
    if _root not in sys.path: sys.path.insert(0, _root)
    from platform_bridge.log_config import install_fastapi_trace_middleware

    app = FastAPI(
        title="L3 工作流编排引擎",
        version="0.1.0",
        description="Durable、可恢复、可审批的工作流编排服务（:8300）",
        lifespan=lifespan,
    )
    _traced_app = install_fastapi_trace_middleware(app, layer="L3", service="l3-workflow")
    if _traced_app is not None:
        app = _traced_app
    if os.environ.get("AICODING_CORS_STANDALONE", "true").lower() != "false":
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    app.state.settings = resolved_settings
    app.state.service = app_service
    app.state.scheduler = app_scheduler

    @app.get("/healthz", tags=["health"])
    async def healthz() -> dict[str, Any]:
        """健康检查：返回 200 与当前存储状态。"""
        info = await app_service.health()
        return {"status": "ok", **info}

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        return errors.error_response(500, str(exc), error_type="internal_error",
                                     code="internal_error")

    app.include_router(workflows.router)
    app.include_router(runs.router)
    app.include_router(approvals.router)
    app.include_router(schedules.router)
    return app


def create_app_from_env(**kwargs: Any) -> FastAPI:
    """按当前环境变量创建应用（供 uvicorn/CLI 使用）。"""
    return create_app(load_settings(), **kwargs)


__all__ = ["create_app", "create_app_from_env"]
