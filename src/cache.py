import asyncio
from collections import OrderedDict


class AsyncLRUCache:
    """URL 리다이렉트를 위한 스레드 안전 비동기 LRU 캐시"""

    def __init__(self, maxsize: int = 10000):
        self._cache: OrderedDict[str, str] = OrderedDict()
        self._maxsize = maxsize
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> str | None:
        """캐시에서 값을 가져오고, 맨 끝(가장 최근 사용)으로 옮긴다"""
        async with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
            return None

    async def set(self, key: str, value: str):
        """캐시에 값을 저장하고, 용량이 차면 가장 오래된 항목을 제거한다"""
        async with self._lock:
            if key in self._cache:
                self._cache[key] = value
                self._cache.move_to_end(key)
            else:
                if len(self._cache) >= self._maxsize:
                    self._cache.popitem(last=False)
                self._cache[key] = value

    async def clear(self):
        """캐시의 모든 항목을 비운다"""
        async with self._lock:
            self._cache.clear()

    async def size(self) -> int:
        """현재 캐시 크기를 반환한다"""
        async with self._lock:
            return len(self._cache)
