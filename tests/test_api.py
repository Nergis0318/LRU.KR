import os
import subprocess
import sys

import pytest
from httpx import ASGITransport, AsyncClient

from main import app


@pytest.fixture
async def client():
    """비동기 테스트 클라이언트를 생성한다"""
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as ac:
        yield ac


def test_import_without_db_env():
    """DB 환경 변수가 없어도 앱 모듈이 문제없이 임포트되어야 한다"""
    env = {k: v for k, v in os.environ.items() if k != "DB"}
    proc = subprocess.run(
        [sys.executable, "-c", "import main; assert main.app is not None"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.anyio
async def test_root_endpoint(client):
    """루트 엔드포인트가 보안, SEO, 접근성 마크업을 갖춘 HTML을 반환하는지 테스트한다"""
    response = await client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "Cache-Control" in response.headers
    assert "Content-Security-Policy" in response.headers

    html = response.text
    assert '<html lang="ko">' in html
    assert '<label for="url"' in html
    assert 'role="status"' in html
    assert 'aria-live="polite"' in html
    assert 'rel="canonical"' in html
    assert "cdn.tailwindcss.com" not in html
    assert "pretendardvariable-dynamic-subset.min.css" in html
    assert "@font-face" not in html
    assert 'integrity="sha384-' in html
    assert f"Version: {app.version}" in html
    assert 'target="_blank"' in html
    assert 'rel="noopener noreferrer"' in html


@pytest.mark.anyio
async def test_static_assets_and_docs_work(client):
    """정적 CSS/JS와 Swagger 문서가 계속 동작하는지 확인한다"""
    for path in ("/static/styles.css", "/static/app.js", "/docs"):
        resp = await client.get(path)
        assert resp.status_code == 200, f"{path} failed: {resp.status_code}"


@pytest.mark.anyio
async def test_shorten_link(client):
    """URL 단축을 테스트한다"""
    response = await client.post("/api/shorten", json={"url": "https://example.com"})
    assert response.status_code == 200
    data = response.json()
    assert "short_link" in data
    assert data["short_link"].startswith("http://test/")


@pytest.mark.anyio
async def test_shorten_number_link(client):
    """숫자 URL 단축이 6자리 이상을 사용하는지 테스트한다"""
    response = await client.post(
        "/api/shorten/number", json={"url": "https://example.com"}
    )
    assert response.status_code == 200
    data = response.json()
    key = data["short_link"].split("/")[-1]
    assert key.isdigit()
    assert len(key) >= 6


@pytest.mark.anyio
async def test_shorten_emoji_link(client):
    """이모지 URL 단축이 ZWJ 시퀀스를 피하는지 테스트한다"""
    for _ in range(20):
        response = await client.post(
            "/api/shorten/emoji", json={"url": "https://example.com"}
        )
        assert response.status_code == 200
        key = response.json()["short_link"].split("/")[-1]
        assert "\u200d" not in key
        assert len(key) == 1


@pytest.mark.anyio
async def test_redirect(client):
    """리다이렉트 기능과 Cache-Control을 테스트한다"""
    response = await client.post("/api/shorten", json={"url": "https://example.com"})
    short_key = response.json()["short_link"].split("/")[-1]

    response = await client.get(f"/{short_key}", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "https://example.com"
    assert "Cache-Control" in response.headers


@pytest.mark.anyio
async def test_redirect_cache(client):
    """두 번째 요청에서 리다이렉트가 캐시를 사용하는지 테스트한다"""
    response = await client.post("/api/shorten", json={"url": "https://example.com"})
    short_key = response.json()["short_link"].split("/")[-1]

    response1 = await client.get(f"/{short_key}", follow_redirects=False)
    assert response1.status_code == 307

    response2 = await client.get(f"/{short_key}", follow_redirects=False)
    assert response2.status_code == 307
    assert response2.headers["location"] == "https://example.com"


@pytest.mark.anyio
async def test_nonexistent_key_and_404_page(client, fake_redis):
    """없는 키와 JSON이 아닌 키는 깔끔한 404 HTML과 함께 404(500 아님)를 반환한다"""
    await fake_redis.setex("qr:probe", 60, b"pngbytes")

    for path in ("/nonexistent123456", "/ZYLL", "/1", "/qr:probe"):
        response = await client.get(path)
        assert response.status_code == 404, f"{path} returned {response.status_code}"
        assert "text/html" in response.headers["content-type"]
        assert '<html lang="ko">' in response.text
        assert "@font-face" not in response.text


@pytest.mark.anyio
async def test_redirect_does_not_mask_db_errors(client, monkeypatch):
    """Redis 연결 오류가 404로 삼켜져서는 안 된다"""
    import main
    import src.function

    class BrokenDB:
        def json(self):
            class _J:
                async def get(self, *args, **kwargs):
                    raise ConnectionError("valkey down")

            return _J()

    async def _broken():
        return BrokenDB()

    monkeypatch.setattr(src.function, "get_redis", _broken)
    monkeypatch.setattr(main, "get_redis", _broken)

    with pytest.raises(ConnectionError):
        await client.get("/somekey")


@pytest.mark.anyio
async def test_qr_endpoint_html_file_and_no_orphan_on_error(
    client, fake_redis, monkeypatch
):
    """POST /api/shorten/qr은 HTML 또는 PNG를 반환하고, 실패 시 고아 키를 남기지 않는다"""
    resp_html = await client.post(
        "/api/shorten/qr", json={"data": "https://example.com"}
    )
    assert resp_html.status_code == 200
    assert "text/html" in resp_html.headers["content-type"]
    assert 'src="data:image/png;base64,' in resp_html.text

    # Redis에 생성된 키가 실제로 리다이렉트되는지 확인
    assert len(fake_redis._json_store) == 1
    created_key = next(iter(fake_redis._json_store))
    redir = await client.get(f"/{created_key}", follow_redirects=False)
    assert redir.status_code == 307
    assert redir.headers["location"] == "https://example.com"

    # file=true면 PNG를 반환한다
    resp_file = await client.post(
        "/api/shorten/qr?file=true", json={"data": "https://example.com"}
    )
    assert resp_file.status_code == 200
    assert resp_file.headers["content-type"] == "image/png"
    assert resp_file.content.startswith(b"\x89PNG")

    # null 허용 선택 필드가 동작한다
    resp_nulls = await client.post(
        "/api/shorten/qr?file=true",
        json={
            "data": "https://example.org",
            "version": None,
            "error_correction": None,
            "box_size": None,
            "border": None,
            "mask_pattern": None,
        },
    )
    assert resp_nulls.status_code == 200
    assert resp_nulls.content.startswith(b"\x89PNG")

    # QR 생성 중 실패해도 Redis에 고아 키가 남지 않아야 한다
    import main

    def _boom(*args, **kwargs):
        raise ValueError("qr failed")

    monkeypatch.setattr(main, "generate_qr_code_image", _boom)
    keys_before = set(fake_redis._json_store.keys())
    with pytest.raises(ValueError):
        await client.post(
            "/api/shorten/qr", json={"data": "https://orphan-check.example"}
        )
    assert set(fake_redis._json_store.keys()) == keys_before


@pytest.mark.anyio
async def test_cors_does_not_reflect_arbitrary_origin(client):
    """CORS는 자격 증명이 활성화된 상태에서 임의의 오리진을 반사해서는 안 된다"""
    bad = await client.options(
        "/api/shorten",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert bad.headers.get("access-control-allow-origin") != "https://evil.example"
    assert bad.headers.get("access-control-allow-credentials") != "true"

    good = await client.options(
        "/api/shorten",
        headers={
            "Origin": "https://lru.kr",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert good.headers.get("access-control-allow-origin") == "https://lru.kr"
    assert good.headers.get("access-control-allow-credentials") != "true"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "javascript:alert(1)",
        "JAVASCRIPT:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "file:///etc/passwd",
        "//evil.example",
        "https://user:pass@example.com",
        "http://127.0.0.1:8080",
        "http://localhost:8000",
        "http://169.254.169.254/latest",
        "http://[::1]/admin",
        "https://example.com/\r\nInjected: yes",
        "https://example.com/" + "a" * 2048,
    ],
)
async def test_url_validation_rejects_unsafe_inputs(client, bad_url):
    """위험한 스킴, userinfo, 로컬/사설 IP, 제어 문자, 초과 길이 URL은 거부된다"""
    r1 = await client.post("/api/shorten", json={"url": bad_url})
    assert r1.status_code == 422, f"/api/shorten accepted {bad_url!r}"

    r2 = await client.post("/api/shorten/qr", json={"data": bad_url})
    assert r2.status_code == 422, f"/api/shorten/qr accepted {bad_url!r}"


@pytest.mark.anyio
async def test_custom_key_auth_validation_and_conflict(client, monkeypatch):
    """커스텀 키는 인증(실패 시 차단), 예약어, 문자, 충돌을 검증한다"""
    from src.variable import Config

    # API_KEY가 없으면 실패 시 차단(fail-closed)
    monkeypatch.setattr(Config, "API_KEY", None)
    r_unset = await client.post(
        "/api/shorten/custom",
        json={"url": "https://example.com", "custom_key": "mykey"},
        headers={"X-API-KEY": ""},
    )
    assert r_unset.status_code == 401

    monkeypatch.setattr(Config, "API_KEY", "secret-key")
    r_unauth = await client.post(
        "/api/shorten/custom",
        json={"url": "https://example.com", "custom_key": "mykey"},
    )
    assert r_unauth.status_code == 401

    for bad_key in (
        "docs",
        "api",
        "metrics",
        "robots.txt",
        "favicon.ico",
        "sitemap.xml",
        "a/b",
        "qr:x",
        "",
    ):
        r_bad = await client.post(
            "/api/shorten/custom",
            json={"url": "https://example.com", "custom_key": bad_key},
            headers={"X-API-KEY": "secret-key"},
        )
        assert r_bad.status_code == 422, f"Accepted invalid custom_key {bad_key!r}"

    r_ok = await client.post(
        "/api/shorten/custom",
        json={"url": "https://example.com", "custom_key": "my-link_1"},
        headers={"X-API-KEY": "secret-key"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["short_link"] == "http://test/my-link_1"

    r_dup = await client.post(
        "/api/shorten/custom",
        json={"url": "https://example.com", "custom_key": "my-link_1"},
        headers={"X-API-KEY": "secret-key"},
    )
    assert r_dup.status_code == 409


@pytest.mark.anyio
async def test_proxy_headers_prevent_http_downgrade(monkeypatch):
    """신뢰된 프록시의 X-Forwarded-Proto: https는 리다이렉트와 단축 링크에서 https://를 유지한다"""
    from src.variable import Config

    monkeypatch.setattr(Config, "API_KEY", "secret-key")
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url="http://lru.kr",
    ) as proxy_client:
        headers = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.10"}

        created = await proxy_client.post(
            "/api/shorten", json={"url": "https://example.com"}, headers=headers
        )
        assert created.status_code == 200
        short_link = created.json()["short_link"]
        assert short_link.startswith("https://lru.kr/")
        key = short_link.split("/")[-1]

        custom = await proxy_client.post(
            "/api/shorten/custom",
            json={"url": "https://example.com", "custom_key": "https-custom"},
            headers={**headers, "X-API-KEY": "secret-key"},
        )
        assert custom.status_code == 200
        assert custom.json()["short_link"] == "https://lru.kr/https-custom"

        slash_redir = await proxy_client.get(
            f"/{key}/", headers=headers, follow_redirects=False
        )
        assert slash_redir.status_code == 307
        assert slash_redir.headers["location"] == f"https://lru.kr/{key}"

    # 신뢰되지 않은 공개 클라이언트는 X-Forwarded-Proto를 위조할 수 없다
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("198.51.100.42", 1234)),
        base_url="http://lru.kr",
    ) as untrusted_client:
        slash_untrusted = await untrusted_client.get(
            "/nonexistent/",
            headers={"X-Forwarded-Proto": "https"},
            follow_redirects=False,
        )
        assert slash_untrusted.status_code == 307
        assert slash_untrusted.headers["location"] == "http://lru.kr/nonexistent"


@pytest.mark.anyio
async def test_head_requests_static_headers_and_sitemap(client):
    """HEAD 요청이 성공하고(405 아님) attachment disposition이 없으며 sitemap.xml이 유효하다"""
    r_create = await client.post("/api/shorten", json={"url": "https://example.com"})
    key = r_create.json()["short_link"].split("/")[-1]

    for path, expected_status in (
        ("/", 200),
        ("/favicon.ico", 200),
        (f"/{key}/favicon.ico", 200),
        ("/robots.txt", 200),
        ("/sitemap.xml", 200),
        (f"/{key}", 307),
        ("/missing-head-key", 404),
    ):
        head_resp = await client.head(path, follow_redirects=False)
        assert head_resp.status_code == expected_status, (
            f"HEAD {path} -> {head_resp.status_code}"
        )
        assert head_resp.content == b""

    robots = await client.get("/robots.txt")
    assert robots.status_code == 200
    assert "text/plain" in robots.headers["content-type"]
    assert "attachment" not in robots.headers.get("content-disposition", "")
    assert "Sitemap:" in robots.text
    assert "Cache-Control" in robots.headers

    for favicon_path in ("/favicon.ico", f"/{key}/favicon.ico"):
        favicon = await client.get(favicon_path)
        assert favicon.status_code == 200
        assert "attachment" not in favicon.headers.get("content-disposition", "")
        assert "Cache-Control" in favicon.headers

    sitemap = await client.get("/sitemap.xml")
    assert sitemap.status_code == 200
    assert "xml" in sitemap.headers["content-type"]
    assert "https://lru.kr/" in sitemap.text


@pytest.mark.anyio
async def test_metrics_cardinality_and_access_control(client, monkeypatch):
    """메트릭은 라우트 템플릿 레이블(원시 단축 키 아님)을 사용하며 외부 비인증 접근을 차단한다"""
    from src.variable import Config

    monkeypatch.setattr(Config, "API_KEY", "secret-key")
    await client.get("/secretKeyProbe1", follow_redirects=False)
    await client.get("/secretKeyProbe2/extra", follow_redirects=False)

    # 로컬/사설 클라이언트는 성공한다 (예: Docker Prometheus)
    metrics_resp = await client.get("/metrics")
    assert metrics_resp.status_code == 200
    text = metrics_resp.text
    assert "lru_kr_requests_total" in text
    assert "/secretKeyProbe1" not in text
    assert "/secretKeyProbe2" not in text
    assert 'endpoint="/{short_key}"' in text
    assert 'endpoint="unmatched"' in text

    # 프록시 X-Forwarded-For를 통한 외부 클라이언트는 토큰 없으면 차단된다
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url="http://test",
    ) as proxied_client:
        blocked = await proxied_client.get(
            "/metrics", headers={"X-Forwarded-For": "203.0.113.55"}
        )
        assert blocked.status_code == 403

        allowed = await proxied_client.get(
            "/metrics",
            headers={
                "X-Forwarded-For": "203.0.113.55",
                "X-API-KEY": "secret-key",
            },
        )
        assert allowed.status_code == 200


@pytest.mark.anyio
async def test_rate_limit_on_write_endpoints(client, monkeypatch):
    """쓰기 API는 X-RateLimit-* 및 Retry-After 헤더와 함께 IP별 속도 제한을 적용한다"""
    from src.variable import Config

    monkeypatch.setattr(Config, "RATE_LIMIT_PER_MINUTE", 3)

    for i in range(3):
        resp = await client.post(
            "/api/shorten", json={"url": f"https://example.com/{i}"}
        )
        assert resp.status_code == 200
        assert resp.headers["X-RateLimit-Limit"] == "3"
        assert resp.headers["X-RateLimit-Remaining"] == str(2 - i)

    blocked = await client.post(
        "/api/shorten", json={"url": "https://example.com/over"}
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) >= 1


@pytest.mark.anyio
async def test_cache_set_updates_existing_key():
    """AsyncLRUCache.set은 키가 이미 있으면 값을 갱신한다"""
    from src.cache import AsyncLRUCache

    cache = AsyncLRUCache(maxsize=10)
    await cache.set("k", "https://first.example")
    await cache.set("k", "https://second.example")
    assert await cache.get("k") == "https://second.example"


@pytest.mark.anyio
async def test_web_shorten_is_fail_closed_and_honors_type(client, monkeypatch):
    """웹 엔드포인트는 검증된 토큰이 없으면 거부하고 요청된 키 유형을 선택한다"""
    import main
    from src.variable import Config

    monkeypatch.setattr(Config, "TURNSTILE_SECRET", None)
    r_missing_secret = await client.post(
        "/api/shorten/web",
        json={"url": "https://example.com", "cf-turnstile-response": "token"},
    )
    assert r_missing_secret.status_code == 403

    async def _verified(token, remoteip, action):
        return True

    monkeypatch.setattr(main, "verify_turnstile", _verified)
    r_ok = await client.post(
        "/api/shorten/web",
        json={
            "url": "https://example.com",
            "cf-turnstile-response": "token",
            "shorten_type": "number",
        },
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["short_link"].split("/")[-1].isdigit()

    async def _rejected(token, remoteip, action):
        return False

    monkeypatch.setattr(main, "verify_turnstile", _rejected)
    r_bad = await client.post(
        "/api/shorten/web",
        json={"url": "https://example.com", "cf-turnstile-response": "token"},
    )
    assert r_bad.status_code == 403


@pytest.mark.anyio
async def test_verify_turnstile_checks_action_and_hostname(monkeypatch):
    """siteverify 결과는 success, action, 허용된 호스트명과 모두 일치해야 한다"""
    from src import turnstile
    from src.variable import Config

    monkeypatch.setattr(Config, "TURNSTILE_SECRET", "secret")
    monkeypatch.setattr(Config, "TURNSTILE_HOSTNAMES", ["lru.kr"])
    payload = {"success": True, "action": "shorten", "hostname": "lru.kr"}

    class FakeResponse:
        status_code = 200

        def json(self):
            return payload

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr(turnstile.httpx, "AsyncClient", FakeClient)

    assert await turnstile.verify_turnstile("token", "203.0.113.10", "shorten")
    assert not await turnstile.verify_turnstile("token", None, "login")

    payload["hostname"] = "evil.example"
    assert not await turnstile.verify_turnstile("token", None, "shorten")

    payload.update(hostname="lru.kr", success=False)
    assert not await turnstile.verify_turnstile("token", None, "shorten")

    assert not await turnstile.verify_turnstile("", None, "shorten")
    assert not await turnstile.verify_turnstile("x" * 2049, None, "shorten")
