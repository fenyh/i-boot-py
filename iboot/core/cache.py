from __future__ import annotations

import json
import logging
import time
from secrets import token_hex
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError


class Cache:
    """小范围、可替换的异步缓存接口, 值按 JSON 存取。"""

    async def get(self, key: str) -> Any | None:
        raise NotImplementedError

    async def set(self, key: str, value: Any, ttl: int | None = None) -> None:
        raise NotImplementedError

    async def delete(self, key: str) -> None:
        raise NotImplementedError

    async def version(self, group: str) -> str:
        return str(await self.get("iboot:version:" + group) or "0")

    async def invalidate(self, group: str) -> None:
        try:
            await self.set("iboot:version:" + group, token_hex(8), ttl=1200)
        except RedisError:
            logging.exception("Invalidation failed for %s", group)

    async def close(self) -> None:
        return None


class MemoryCache(Cache):
    def __init__(self) -> None:
        self._values: dict[str, tuple[float | None, str]] = {}

    async def get(self, key: str) -> Any | None:
        item = self._values.get(key)
        if item is None:
            return None
        expires, value = item
        if expires is not None and expires <= time.monotonic():
            self._values.pop(key, None)
            return None
        return json.loads(value)

    async def set(self, key: str, value: Any, ttl: int | None = None) -> None:
        if ttl is not None and ttl <= 0:
            await self.delete(key)
            return
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        expires = None if ttl is None else time.monotonic() + ttl
        if len(self._values) >= 256 and key not in self._values:
            self._values.pop(next(iter(self._values)))
        self._values[key] = (expires, encoded)

    async def delete(self, key: str) -> None:
        self._values.pop(key, None)


class RedisCache(Cache):
    def __init__(self, url: str) -> None:
        self.client = Redis.from_url(url, socket_timeout=3)

    async def get(self, key: str) -> Any | None:
        value = await self.client.get(key)
        return None if value is None else json.loads(value)

    async def set(self, key: str, value: Any, ttl: int | None = None) -> None:
        if ttl is not None and ttl <= 0:
            await self.delete(key)
            return
        await self.client.set(
            key, json.dumps(value, ensure_ascii=False, separators=(",", ":")), ex=ttl
        )

    async def delete(self, key: str) -> None:
        await self.client.delete(key)

    async def close(self) -> None:
        await self.client.aclose()
