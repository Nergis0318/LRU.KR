import asyncio
import time
from statistics import mean, median, stdev

import pytest
from httpx import ASGITransport, AsyncClient

from main import app


@pytest.fixture
async def client(monkeypatch):
    """처리량 테스트를 위해 속도 제한을 끈 비동기 테스트 클라이언트를 생성한다"""
    from src.variable import Config

    monkeypatch.setattr(Config, "RATE_LIMIT_PER_MINUTE", 0)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as ac:
        yield ac


@pytest.mark.anyio
async def test_redirect_latency(client):
    """리다이렉트 지연 시간을 측정한다"""
    # 먼저 단축 링크를 생성한다
    response = await client.post("/api/shorten", json={"url": "https://example.com"})
    short_key = response.json()["short_link"].split("/")[-1]

    # 캐시를 예열한다
    await client.get(f"/{short_key}", follow_redirects=False)

    # 캐시된 리다이렉트의 지연 시간을 측정한다
    latencies = []
    for _ in range(100):
        start = time.time()
        await client.get(f"/{short_key}", follow_redirects=False)
        latencies.append((time.time() - start) * 1000)  # 밀리초로 변환

    print("\nRedirect Latency (cached):")
    print(f"  Mean: {mean(latencies):.2f}ms")
    print(f"  Median: {median(latencies):.2f}ms")
    print(f"  Std Dev: {stdev(latencies):.2f}ms")
    print(f"  Min: {min(latencies):.2f}ms")
    print(f"  Max: {max(latencies):.2f}ms")
    print(f"  P95: {sorted(latencies)[94]:.2f}ms")
    print(f"  P99: {sorted(latencies)[98]:.2f}ms")


@pytest.mark.anyio
async def test_shorten_throughput(client):
    """URL 단축 처리량을 측정한다"""
    num_requests = 50
    start = time.time()

    tasks = [
        client.post("/api/shorten", json={"url": f"https://example.com/{i}"})
        for i in range(num_requests)
    ]
    await asyncio.gather(*tasks)

    duration = time.time() - start
    throughput = num_requests / duration

    print("\nURL Shortening Throughput:")
    print(f"  Requests: {num_requests}")
    print(f"  Duration: {duration:.2f}s")
    print(f"  Throughput: {throughput:.2f} req/s")


@pytest.mark.anyio
async def test_key_generation_performance(client):
    """키 생성 성능을 측정한다"""
    num_requests = 100
    latencies = []

    for i in range(num_requests):
        start = time.time()
        await client.post("/api/shorten", json={"url": f"https://example.com/{i}"})
        latencies.append((time.time() - start) * 1000)

    print("\nKey Generation Performance:")
    print(f"  Mean: {mean(latencies):.2f}ms")
    print(f"  Median: {median(latencies):.2f}ms")
    print(f"  P95: {sorted(latencies)[94]:.2f}ms")
    print(f"  P99: {sorted(latencies)[98]:.2f}ms")


@pytest.mark.anyio
async def test_cache_hit_rate(client):
    """캐시 적중률을 측정한다"""
    # 여러 단축 링크를 생성한다
    keys = []
    for i in range(10):
        response = await client.post(
            "/api/shorten", json={"url": f"https://example.com/{i}"}
        )
        keys.append(response.json()["short_link"].split("/")[-1])

    # 각 키에 여러 번 접근한다
    for _ in range(10):
        for key in keys:
            await client.get(f"/{key}", follow_redirects=False)

    # 메트릭을 가져온다
    response = await client.get("/metrics")
    metrics = response.text

    # 캐시 메트릭을 파싱한다
    cache_hits = 0
    cache_misses = 0
    for line in metrics.split("\n"):
        if 'lru_kr_cache_hits_total{cache_type="url"}' in line:
            cache_hits = float(line.split()[-1])
        elif 'lru_kr_cache_misses_total{cache_type="url"}' in line:
            cache_misses = float(line.split()[-1])

    total = cache_hits + cache_misses
    hit_rate = (cache_hits / total * 100) if total > 0 else 0

    print("\nCache Performance:")
    print(f"  Cache Hits: {int(cache_hits)}")
    print(f"  Cache Misses: {int(cache_misses)}")
    print(f"  Hit Rate: {hit_rate:.2f}%")

    assert hit_rate > 50, "Cache hit rate should be above 50%"
