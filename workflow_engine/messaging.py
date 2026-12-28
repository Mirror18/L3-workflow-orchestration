"""RabbitMQ 消息总线（aio-pika）：L3 定时任务队列（l3.workflow.schedule）。"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import aio_pika

logger = logging.getLogger(__name__)

WORKFLOW_QUEUE = "l3.workflow.schedule"
DLX_EXCHANGE = "aicoding.dlx"
DEAD_LETTER_QUEUE = "l3.workflow.schedule.dlq"


class RabbitMQMessaging:
    """轻量 RabbitMQ 客户端：发布事件 + 消费定时任务队列。"""

    def __init__(self, url: str, *, queue_name: str = WORKFLOW_QUEUE) -> None:
        self.url = url
        self.queue_name = queue_name
        self._connection: aio_pika.RobustConnection | None = None
        self._channel: aio_pika.abc.AbstractRobustChannel | None = None
        self._queue: aio_pika.abc.AbstractQueue | None = None
        self._dlx_exchange: aio_pika.abc.AbstractExchange | None = None
        self._consumer_tag: str | None = None
        self._consumer_task: asyncio.Task | None = None

    async def connect(self) -> None:
        """建立连接、声明定时任务队列。"""
        if self._connection is not None and not self._connection.is_closed:
            return
        self._connection = await aio_pika.connect_robust(self.url)
        self._channel = await self._connection.channel()
        self._queue = await self._channel.declare_queue(self.queue_name, durable=True)
        # 死信交换器 + 死信队列（处理失败的消息进入 DLQ 供人工/后续重放，不再静默丢弃）
        self._dlx_exchange = await self._channel.declare_exchange(
            DLX_EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True
        )
        dlq = await self._channel.declare_queue(DEAD_LETTER_QUEUE, durable=True)
        await dlq.bind(self._dlx_exchange, routing_key=DEAD_LETTER_QUEUE)

    async def close(self) -> None:
        if self._consumer_task is not None:
            self._consumer_task.cancel()
            try:
                await self._consumer_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._consumer_task = None
        if self._connection is not None:
            await self._connection.close()
        self._connection = None
        self._channel = None
        self._queue = None

    async def enqueue_schedule_job(self, payload: dict[str, Any]) -> None:
        """向定时任务队列投递一次工作流运行请求。"""
        await self.connect()
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        message = aio_pika.Message(
            body=body,
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        )
        await self._channel.default_exchange.publish(
            message, routing_key=self.queue_name
        )

    async def start_consumer(self, handler: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
        """启动队列消费者（手动 ack；重复消息由业务幂等兜底）。"""
        await self.connect()
        assert self._queue is not None

        async def _publish_dead_letter(payload: object, error: str) -> None:
            try:
                if self._dlx_exchange is not None:
                    import time as _time
                    await self._dlx_exchange.publish(
                        aio_pika.Message(
                            body=json.dumps(
                                {
                                    "queue": self.queue_name,
                                    "payload": payload,
                                    "error": error[:1000],
                                    "failed_at": _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime()),
                                },
                                ensure_ascii=False,
                                default=str,
                            ).encode("utf-8"),
                            content_type="application/json",
                            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                        ),
                        routing_key=DEAD_LETTER_QUEUE,
                    )
            except Exception:  # noqa: BLE001
                logger.exception("死信投递失败，消息丢弃")

        async def _on_message(message: aio_pika.abc.AbstractIncomingMessage) -> None:
            raw = message.body.decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw)
            except (ValueError, UnicodeDecodeError) as exc:
                logger.warning("非法 MQ 消息转死信队列 %s: %s", DEAD_LETTER_QUEUE, exc)
                await _publish_dead_letter({"raw_body": raw[:4000]}, f"invalid_json: {exc}")
                await message.reject(requeue=False)
                return
            try:
                await handler(payload)
                await message.ack()
            except Exception as exc:  # noqa: BLE001
                logger.exception("处理 MQ 消息失败，转死信队列 %s", DEAD_LETTER_QUEUE)
                await _publish_dead_letter(payload, str(exc))
                await message.reject(requeue=False)

        self._consumer_task = asyncio.create_task(self._queue.consume(_on_message))


__all__ = ["RabbitMQMessaging", "WORKFLOW_QUEUE", "DLX_EXCHANGE", "DEAD_LETTER_QUEUE"]
