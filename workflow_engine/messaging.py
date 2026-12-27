"""RabbitMQ 消息总线（aio-pika）：L3 工作流事件发布与定时任务队列。"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import aio_pika

logger = logging.getLogger(__name__)

EVENTS_EXCHANGE = "aicoding.events"
WORKFLOW_QUEUE = "l3.workflow.schedule"


class RabbitMQMessaging:
    """轻量 RabbitMQ 客户端：发布事件 + 消费定时任务队列。"""

    def __init__(self, url: str, *, queue_name: str = WORKFLOW_QUEUE) -> None:
        self.url = url
        self.queue_name = queue_name
        self._connection: aio_pika.RobustConnection | None = None
        self._channel: aio_pika.abc.AbstractRobustChannel | None = None
        self._exchange: aio_pika.abc.AbstractExchange | None = None
        self._queue: aio_pika.abc.AbstractQueue | None = None
        self._consumer_tag: str | None = None
        self._consumer_task: asyncio.Task | None = None

    async def connect(self) -> None:
        """建立连接、声明 exchange/queue。"""
        if self._connection is not None and not self._connection.is_closed:
            return
        self._connection = await aio_pika.connect_robust(self.url)
        self._channel = await self._connection.channel()
        self._exchange = await self._channel.declare_exchange(
            EVENTS_EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True
        )
        self._queue = await self._channel.declare_queue(self.queue_name, durable=True)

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
        self._exchange = None
        self._queue = None

    async def publish_event(self, routing_key: str, payload: dict[str, Any]) -> None:
        """向 aicoding.events 发布事件（持久化消息）。"""
        await self.connect()
        assert self._exchange is not None
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        message = aio_pika.Message(
            body=body,
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        )
        await self._exchange.publish(message, routing_key=routing_key)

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

        async def _on_message(message: aio_pika.abc.AbstractIncomingMessage) -> None:
            async with message.process(requeue=True):
                try:
                    payload = json.loads(message.body.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as exc:
                    logger.warning("丢弃非法 MQ 消息: %s", exc)
                    return
                try:
                    await handler(payload)
                except Exception:
                    logger.exception("处理 MQ 消息失败，消息将重新入队")
                    raise

        self._consumer_task = asyncio.create_task(self._queue.consume(_on_message))


__all__ = ["RabbitMQMessaging", "EVENTS_EXCHANGE", "WORKFLOW_QUEUE"]
