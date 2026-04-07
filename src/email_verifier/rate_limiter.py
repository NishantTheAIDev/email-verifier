import redis
import logging

logger = logging.getLogger(__name__)

r = redis.Redis(host="redis", port=6379, db=3)


def allow(domain: str, limit=5, window=60):
    key = f"rate:{domain}"

    # atomic increment
    count = r.incr(key)

    if count == 1:
        r.expire(key, window)

    if count > limit:
        logger.warning("Rate limit exceeded for domain %s: %d/%d", domain, count, limit)
        return False

    logger.debug("Rate check for domain %s: %d/%d", domain, count, limit)
    return True
