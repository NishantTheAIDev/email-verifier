import redis.asyncio as redis
import json
import logging

logger = logging.getLogger(__name__)

r = redis.Redis(host="redis", port=6379, db=2)


async def get_cached(email: str):
    data = await r.get(email)
    if data:
        logger.debug("Cache hit for email: %s", email)
    else:
        logger.debug("Cache miss for email: %s", email)
    return json.loads(data.decode()) if data else None


async def set_cache(email: str, result: dict, ttl=86400):
    await r.setex(email, ttl, json.dumps(result))
    logger.debug("Cached result for email: %s", email)
