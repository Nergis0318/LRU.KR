import pytest
import valkey.exceptions


class FakeJSON:
    def __init__(self, store: dict, kv: dict):
        self._store = store
        self._kv = kv

    async def get(self, key: str, path: str = "$"):
        if key in self._kv:
            raise valkey.exceptions.ResponseError(
                "WRONGTYPE Operation against a key holding the wrong kind of value"
            )
        return self._store.get(key)

    async def set(self, key: str, path: str, obj, nx: bool = False):
        if nx and (key in self._store or key in self._kv):
            return None
        self._store[key] = obj
        return "OK"


class FakePipeline:
    def __init__(self, db: "FakeValkey"):
        self._db = db
        self._ops: list = []

    def exists(self, key: str):
        self._ops.append(("exists", (key,)))
        return self

    def incr(self, key: str):
        self._ops.append(("incr", (key,)))
        return self

    def expire(self, key: str, seconds: int):
        self._ops.append(("expire", (key, seconds)))
        return self

    def ttl(self, key: str):
        self._ops.append(("ttl", (key,)))
        return self

    async def execute(self):
        results = []
        for op, args in self._ops:
            results.append(await getattr(self._db, op)(*args))
        self._ops.clear()
        return results


class FakeValkey:
    def __init__(self):
        self._json_store: dict = {}
        self._kv: dict = {}
        self._ttls: dict = {}

    async def exists(self, key: str) -> int:
        return int(key in self._json_store or key in self._kv)

    async def get(self, key: str):
        return self._kv.get(key)

    async def setex(self, key: str, seconds: int, value):
        self._kv[key] = value
        self._ttls[key] = seconds
        return True

    async def incr(self, key: str) -> int:
        val = int(self._kv.get(key, 0)) + 1
        self._kv[key] = str(val).encode()
        return val

    async def expire(self, key: str, seconds: int) -> bool:
        self._ttls[key] = seconds
        return True

    async def ttl(self, key: str) -> int:
        return self._ttls.get(key, -1)

    def pipeline(self):
        return FakePipeline(self)

    def json(self):
        return FakeJSON(self._json_store, self._kv)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def fake_redis(monkeypatch):
    import main
    import src.function

    db = FakeValkey()

    async def _get_redis():
        return db

    monkeypatch.setattr(src.function, "get_redis", _get_redis)
    monkeypatch.setattr(main, "get_redis", _get_redis)
    main.url_cache._cache.clear()
    return db
