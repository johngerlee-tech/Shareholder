from __future__ import annotations

import json
import time
from typing import Any

from config import get_settings


class CacheService:
    """支援 Redis 與本機記憶體 TTL 自動退回的快取服務（盤中分流與排行快取用）"""

    def __init__(self) -> None:
        self._memory: dict[str, tuple[float, str]] = {}
        self._redis = None
        settings = get_settings()
        if settings.redis_url:
            try:
                import redis

                client = redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=1)
                client.ping()
                self._redis = client
            except Exception:
                self._redis = None

    def get_json(self, key: str) -> Any | None:
        if self._redis is not None:
            try:
                raw = self._redis.get(key)
                return json.loads(raw) if raw else None
            except Exception:
                pass
        entry = self._memory.get(key)
        if not entry:
            return None
        expires_at, payload = entry
        if time.time() > expires_at:
            self._memory.pop(key, None)
            return None
        return json.loads(payload)

    def set_json(self, key: str, value: Any, ttl_seconds: int | None = None) -> None:
        ttl = ttl_seconds or get_settings().cache_ttl_seconds
        payload = json.dumps(value, default=str, ensure_ascii=False)
        if self._redis is not None:
            try:
                self._redis.setex(key, ttl, payload)
                return
            except Exception:
                pass
        self._memory[key] = (time.time() + ttl, payload)

    def delete(self, key: str) -> None:
        self._memory.pop(key, None)
        if self._redis is not None:
            try:
                self._redis.delete(key)
            except Exception:
                pass

    def clear(self) -> None:
        self._memory.clear()


cache_service = CacheService()
