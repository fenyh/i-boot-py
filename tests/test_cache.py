import asyncio

from iboot.core.cache import MemoryCache


async def test_memory_cache_ttl_and_delete() -> None:
    cache = MemoryCache()
    await cache.set("same", {"value": 1})
    assert await cache.get("same") == {"value": 1}
    await cache.set("same", {"value": 2}, ttl=1)
    assert await cache.get("same") == {"value": 2}
    await asyncio.sleep(1.05)
    assert await cache.get("same") is None
    await cache.set("gone", "value", ttl=0)
    assert await cache.get("gone") is None
