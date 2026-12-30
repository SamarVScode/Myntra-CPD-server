import json
import threading
import time
from typing import Any, Awaitable, Callable

from cachetools import TTLCache


def canonicalize(params: dict[str, Any]) -> str:
    """Sort dict keys and list values so identical queries share one cache entry."""
    cleaned: dict[str, Any] = {}
    for k in sorted(params.keys()):
        v = params[k]
        if v is None or v == "" or v == []:
            continue
        if isinstance(v, list):
            cleaned[k] = sorted(str(x) for x in v)
        else:
            cleaned[k] = v
    return json.dumps(cleaned, separators=(",", ":"), sort_keys=True)


class CacheStore:
    """Thread-safe bounded in-memory TTL/LRU cache with O(1) version invalidation."""

    def __init__(self, ttl_seconds: int, max_entries: int, run_check_interval_sec: float) -> None:
        self._lock = threading.Lock()
        self._cache: TTLCache[str, Any] = TTLCache(maxsize=max_entries, ttl=ttl_seconds)
        self.run_check_interval_sec = run_check_interval_sec
        self.version: int = 1
        self.mode: str = "memory"
        self.hits: int = 0
        self.misses: int = 0
        self.last_run_id: int | None = None
        self.last_run_check_at: float = 0.0

    def make_key(self, prefix: str, params: dict[str, Any]) -> str:
        return f"cpd:v{self.version}:{prefix}:{canonicalize(params)}"

    def get(self, key: str) -> Any:
        with self._lock:
            if key in self._cache:
                self.hits += 1
                return self._cache[key]
            self.misses += 1
            return None

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._cache[key] = value

    def flush(self, reason: str = "manual") -> int:
        with self._lock:
            self.version += 1
            self._cache.clear()
            ver = self.version
        print(f"[cache] Flushed (reason={reason}, newVersion={ver})", flush=True)
        return ver

    async def ensure_fresh(self, fetch_latest_run_id: Callable[[], Awaitable[int]]) -> None:
        now = time.monotonic()
        if now - self.last_run_check_at < self.run_check_interval_sec:
            return
        self.last_run_check_at = now
        try:
            latest_id = await fetch_latest_run_id()
            if self.last_run_id is not None and latest_id != self.last_run_id:
                self.flush(f"new_run_{latest_id}")
            self.last_run_id = latest_id
        except Exception as exc:
            print(f"[cache] latest_run_id check failed: {exc}", flush=True)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "mode": self.mode,
                "version": self.version,
                "entries": len(self._cache),
                "hits": self.hits,
                "misses": self.misses,
                "lastRunId": self.last_run_id,
            }
