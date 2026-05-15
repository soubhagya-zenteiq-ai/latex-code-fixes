"""
# app/infra/clients/redis.py

This client provides an asynchronous interface to Redis for caching and idempotency.
Similar to GCS, it features a 'dual-mode' fallback mechanism.

ROLE:
1. Deduplication: Ensures the worker doesn't process the same message twice (using NX flags).
2. Distributed Locking: Can be used to prevent race conditions in generation.
3. Temporary Metadata: Stores short-lived state like retry counts or token usage snapshots.

WHY USE THIS WRAPPER:
- Simplifies URL parsing into host/port/db components.
- Provides a consistent interface regardless of whether the proprietary 'lib.clients.redis'
  or the open-source 'redis.asyncio' is being used.
"""

from __future__ import annotations

from typing import Any, Optional
from urllib.parse import urlparse

from lib.utils.logger import logger

from app.core.config import settings


def _parse_REDIS_URL(REDIS_URL: str) -> dict[str, Any]:
    """
    Utility function to decompose a redis:// URL into its components.
    
    Example:
        "redis://:pass@localhost:6379/1" -> {"host": "localhost", "port": 6379, ...}
    """
    if not REDIS_URL:
        return {
            "host": "localhost",
            "port": 6379,
            "db": 0,
            "username": None,
            "password": None,
        }

    parsed = urlparse(REDIS_URL)
    host = parsed.hostname or "localhost"
    port = parsed.port or 6379
    db = 0
    if parsed.path and parsed.path != "/":
        try:
            db = int(parsed.path.lstrip("/"))
        except Exception:
            db = 0

    return {
        "host": host,
        "port": int(port),
        "db": int(db),
        "username": parsed.username,
        "password": parsed.password,
    }


class RedisClient:
    """
    Asynchronous Redis client wrapper with fallback support.
    """

    def __init__(self):
        """
        Initializes state. Connection established via .connect().
        """
        self._client = None
        self._mode = "fallback"

    async def connect(self):
        """
        Connects to the Redis server.
        Attempts to use the internal 'lib.clients.redis' first.
        """
        try:
            from lib.clients.redis import RedisClient as LibRedisClient
            from lib.clients.redis import RedisConfig

            cfg_params = _parse_REDIS_URL(settings.REDIS_URL)
            cfg = RedisConfig(
                host=cfg_params["host"],
                port=cfg_params["port"],
                db=cfg_params["db"],
                username=cfg_params["username"],
                password=cfg_params["password"],
                decode_responses=True,
            )
            self._client = LibRedisClient(cfg)
            await self._client.connect()
            self._mode = "lib"
            logger.info("Using lib.clients.redis")
        except Exception:
            import redis.asyncio as redis

            # Use the official open-source library as a backup
            self._client = redis.from_url(settings.REDIS_URL, decode_responses=True)
            self._mode = "fallback"
            logger.info("Using redis.asyncio fallback")

    async def close(self):
        """
        Gracefully closes the Redis connection.
        """
        if self._client is None:
            return
        if self._mode == "lib":
            await self._client.disconnect()
        else:
            await self._client.close()

    async def get(self, key: str) -> Optional[str]:
        """
        Retrieves a value from Redis by its key.
        """
        return await self._client.get(key)

    async def setex(self, key: str, ttl: int, value: str) -> None:
        """
        Sets a value with an expiration time (TTL).
        
        Args:
            ttl: Time-to-live in seconds.
        """
        if self._mode == "lib":
            await self._client.set(key, value, ex=int(ttl))
        else:
            await self._client.setex(key, int(ttl), value)

    async def delete(self, *keys: str) -> int:
        """
        Deletes one or more keys. Returns the number of keys deleted.
        """
        if not keys:
            return 0
        return await self._client.delete(*keys)

    async def ttl(self, key: str) -> int:
        """
        Returns the remaining time-to-live for a key.
        """
        return int(await self._client.ttl(key))

    async def set_nx_ex(self, key: str, value: str, ex: int) -> bool:
        """
        ATOMIC: Sets a value only if the key DOES NOT exist (NX), 
        and applies an expiration (EX).
        
        This is used for idempotency. If this returns False, it means
        the message is already being processed by another worker.
        """
        if self._mode == "lib":
            return bool(await self._client.set(key, value, nx=True, ex=int(ex)))
        res = await self._client.set(key, value, nx=True, ex=int(ex))
        return bool(res)

    async def scan_iter(self, match: str, count: int = 200):
        """
        Safely iterates over keys matching a pattern without blocking the server.
        """
        if hasattr(self._client, "scan_iter"):
            async for k in self._client.scan_iter(match=match, count=count):
                yield k
        else:
            # Dangerous O(N) fallback if scan_iter isn't available
            logger.warning("Using KEYS command fallback for scan_iter - O(N) risk")
            keys = await self._client.keys(match)
            for k in keys:
                yield k

