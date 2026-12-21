"""Request limits that stop one runaway client from using up the API threads or the paid AI calls.

Counters live in Redis, so every API process shares them. When Redis cannot be reached a limit is skipped (it fails
open): a broken counter must never take the app down. A limit of 0 (see config.py) turns that limit off."""

import logging
import time

from fastapi import HTTPException, Request
from redis import Redis
from redis.exceptions import RedisError

from app.core.config import settings

log = logging.getLogger(__name__)
_client: Redis | None = None


def redis_client() -> Redis:
    """One Redis client per process, with short timeouts so a down Redis costs milliseconds, not seconds."""
    global _client
    if _client is None:
        _client = Redis.from_url(settings.redis_url, socket_connect_timeout=0.3, socket_timeout=0.3)
    return _client


def client_address(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def rate_limit(bucket: str, setting_name: str):
    """FastAPI dependency: at most `settings.<setting_name>` requests a minute per client address in this bucket."""
    def dependency(request: Request) -> None:
        limit = getattr(settings, setting_name)
        if limit <= 0:
            return
        now = int(time.time())
        key = f"rl:{bucket}:{client_address(request)}:{now // 60}"
        try:
            client = redis_client()
            count = client.incr(key)
            if count == 1:
                client.expire(key, 90)
        except (RedisError, OSError):
            return
        if count > limit:
            raise HTTPException(429, "Too many requests. Please wait a moment and try again.",
                                headers={"Retry-After": str(60 - now % 60)})
    return dependency


def concurrency_slot(name: str, setting_name: str, ttl_s: int):
    """FastAPI dependency (with yield): at most `settings.<setting_name>` requests of this kind run at once, in all API
    processes together. The counter expires after `ttl_s` quiet seconds, so a crashed process cannot hold slots forever."""
    def dependency():
        limit = getattr(settings, setting_name)
        if limit <= 0:
            yield
            return
        key = f"cc:{name}"
        try:
            client = redis_client()
            count = client.incr(key)
            client.expire(key, ttl_s)
        except (RedisError, OSError):
            yield
            return
        if count > limit:
            _release(key)
            raise HTTPException(429, "Several questions are being answered right now. Please try again in a few seconds.",
                                headers={"Retry-After": "5"})
        try:
            yield
        finally:
            _release(key)
    return dependency


def _release(key: str) -> None:
    try:
        client = redis_client()
        if client.decr(key) < 0:
            client.set(key, 0, ex=60)
    except (RedisError, OSError):
        pass


def task_lock(key: str, ttl_s: int) -> str | None:
    """Take a named lock for `ttl_s` seconds. Returns its token, or None when another holder has it. When Redis cannot be
    reached the lock is taken anyway ("held" by nobody), so work is never blocked by a missing Redis."""
    token = f"{time.time()}"
    try:
        if redis_client().set(f"lock:{key}", token, nx=True, ex=ttl_s):
            return token
        return None
    except (RedisError, OSError):
        return "no-redis"


def release_task_lock(key: str, token: str | None) -> None:
    if not token or token == "no-redis":
        return
    try:
        client = redis_client()
        if client.get(f"lock:{key}") == token.encode():
            client.delete(f"lock:{key}")
    except (RedisError, OSError):
        pass


def task_lock_held(key: str) -> bool:
    """True when a worker holds this lock. Unknown (Redis unreachable) counts as held: callers then leave things alone."""
    try:
        return bool(redis_client().exists(f"lock:{key}"))
    except (RedisError, OSError):
        return True
