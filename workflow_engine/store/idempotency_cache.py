"""L3 幂等响应缓存（Redis）：PG 精简表为真相源，Redis 仅加速；不可用时显式降级。"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

_IDEM_CACHE_PREFIX = "aicoding:l3:idem:"


class IdempotencyCache:
    """按幂等键缓存步骤输出（TTL 取 expires_at），Redis 异常只告警并回退 PG。"""

    def __init__(self) -> None:
        self._redis: Any | None = None
        self._checked = False

    async def _client(self) -> Any | None:
        """惰性初始化 Redis 客户端；未配置/不可用返回 None。"""
        if self._checked:
            return self._redis
        self._checked = True
        url = os.environ.get("AICODING_REDIS_URL") or ""
        if not url:
            try:
                import sys
                from pathlib import Path as _Path

                _root = str(_Path(__file__).resolve().parents[3])
                if _root not in sys.path:
                    sys.path.insert(0, _root)
                from platform_bridge import nacos_config

                url = nacos_config.get("aicoding.redis.url", "")
            except Exception as exc:  # noqa: BLE001 - 显式降级
                logger.warning(
                    "event=degrade component=l3_idem_cache reason=redis_config_unavailable "
                    "fallback=pg_record error=%s", str(exc)[:200],
                )
                url = ""
        if not url:
            return None
        try:
            import redis.asyncio as aioredis

            self._redis = aioredis.from_url(url, decode_responses=True)
            await self._redis.ping()
        except Exception as exc:  # noqa: BLE001 - 显式降级：只告警，不中断
            logger.warning(
                "event=degrade component=l3_idem_cache reason=redis_unavailable "
                "fallback=pg_record error=%s", str(exc)[:200],
            )
            self._redis = None
        return self._redis

    async def get(self, key: str) -> dict[str, Any] | None:
        client = await self._client()
        if client is None:
            return None
        try:
            raw = await client.get(_IDEM_CACHE_PREFIX + key)
            if raw:
                return json.loads(raw)
        except Exception as exc:  # noqa: BLE001 - 显式降级
            logger.warning(
                "event=degrade component=l3_idem_cache reason=redis_read_failed "
                "fallback=pg_record key=%s error=%s", key, str(exc)[:200],
            )
        return None

    async def set(self, key: str, output: dict[str, Any], expires_at: str | None) -> None:
        client = await self._client()
        if client is None:
            return
        try:
            ttl = 86400
            if expires_at:
                from datetime import datetime, timezone

                try:
                    exp = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
                    ttl = max(1, int((exp - datetime.now(timezone.utc)).total_seconds()))
                except ValueError:
                    pass
            await client.set(_IDEM_CACHE_PREFIX + key, json.dumps(output, ensure_ascii=False), ex=ttl)
        except Exception as exc:  # noqa: BLE001 - 显式降级
            logger.warning(
                "event=degrade component=l3_idem_cache reason=redis_write_failed "
                "fallback=pg_record key=%s error=%s", key, str(exc)[:200],
            )

    async def close(self) -> None:
        if self._redis is not None:
            try:
                await self._redis.aclose()
            except Exception:  # noqa: BLE001 - 关闭失败不影响主流程
                pass
            self._redis = None
