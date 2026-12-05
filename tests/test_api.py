import os
import subprocess
import sys

import pytest
from httpx import ASGITransport, AsyncClient

from main import app


@pytest.fixture
async def client():
    """Create async test client"""
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as ac:
        yield ac


def test_import_without_db_env():
    """App module should import cleanly even when DB env var is unset"""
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
    """Test root endpoint returns HTML with expected security, SEO, and a11y markup"""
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
    """Static CSS/JS and Swagger docs remain functional"""
    for path in ("/static/styles.css", "/static/app.js", "/docs"):
        resp = await client.get(path)
        assert resp.status_code == 200, f"{path} failed: {resp.status_code}"


@pytest.mark.anyio
async def test_shorten_link(client):
    """Test URL shortening"""
    response = await client.post("/api/shorten", json={"url": "https://example.com"})
    assert response.status_code == 200
    data = response.json()
    assert "short_link" in data
    assert data["short_link"].startswith("http://test/")


@pytest.mark.anyio
async def test_shorten_number_link(client):
    """Test numeric URL shortening uses >=6 digits"""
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
    """Test emoji URL shortening avoids ZWJ sequences"""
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
    """Test redirect functionality and Cache-Control"""
    response = await client.post("/api/shorten", json={"url": "https://example.com"})
    short_key = response.json()["short_link"].split("/")[-1]

    response = await client.get(f"/{short_key}", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "https://example.com"
    assert "Cache-Control" in response.headers


@pytest.mark.anyio
async def test_redirect_cache(client):
    """Test that redirect uses cache on second request"""
    response = await client.post("/api/shorten", json={"url": "https://example.com"})
    short_key = response.json()["short_link"].split("/")[-1]

    response1 = await client.get(f"/{short_key}", follow_redirects=False)
    assert response1.status_code == 307

    response2 = await client.get(f"/{short_key}", follow_redirects=False)
    assert response2.status_code == 307
    assert response2.headers["location"] == "https://example.com"


@pytest.mark.anyio
async def test_nonexistent_key_and_404_page(client, fake_redis):
    """Missing keys and non-JSON keys return 404 (not 500) with clean 404 HTML"""
    await fake_redis.setex("qr:probe", 60, b"pngbytes")

    for path in ("/nonexistent123456", "/ZYLL", "/1", "/qr:probe"):
        response = await client.get(path)
        assert response.status_code == 404, f"{path} returned {response.status_code}"
        assert "text/html" in response.headers["content-type"]
        assert '<html lang="ko">' in response.text
        assert "@font-face" not in response.text


@pytest.mark.anyio
async def test_redirect_does_not_mask_db_errors(client, monkeypatch):
    """Redis connection errors must not be swallowed as 404"""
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
    """POST /api/shorten/qr returns HTML or PNG and leaves no orphan keys on failure"""
    resp_html = await client.post(
        "/api/shorten/qr", json={"data": "https://example.com"}
    )
    assert resp_html.status_code == 200
    assert "text/html" in resp_html.headers["content-type"]
    assert 'src="data:image/png;base64,' in resp_html.text

    # Created key in Redis actually redirects
    assert len(fake_redis._json_store) == 1
    created_key = next(iter(fake_redis._json_store))
    redir = await client.get(f"/{created_key}", follow_redirects=False)
    assert redir.status_code == 307
    assert redir.headers["location"] == "https://example.com"

    # file=true returns PNG
    resp_file = await client.post(
        "/api/shorten/qr?file=true", json={"data": "https://example.com"}
    )
    assert resp_file.status_code == 200
    assert resp_file.headers["content-type"] == "image/png"
    assert resp_file.content.startswith(b"\x89PNG")

    # Nullable optional fields work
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

    # Failure during QR generation must not leave an orphan key in Redis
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
    """CORS must not reflect arbitrary origins with credentials enabled"""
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
    """Dangerous schemes, userinfo, local/private IPs, control chars, and oversized URLs are rejected"""
    r1 = await client.post("/api/shorten", json={"url": bad_url})
    assert r1.status_code == 422, f"/api/shorten accepted {bad_url!r}"

    r2 = await client.post("/api/shorten/qr", json={"data": bad_url})
    assert r2.status_code == 422, f"/api/shorten/qr accepted {bad_url!r}"


@pytest.mark.anyio
async def test_custom_key_auth_validation_and_conflict(client, monkeypatch):
    """Custom key validates auth (fail-closed), reserved words, characters, and conflicts"""
    from src.variable import Config

    # Fail-closed when API_KEY is unset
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
    """Trusted proxy X-Forwarded-Proto: https preserves https:// on redirects and short links"""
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

    # Untrusted public client cannot spoof X-Forwarded-Proto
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
    """HEAD requests succeed (no 405), no attachment disposition, sitemap.xml valid"""
    r_create = await client.post("/api/shorten", json={"url": "https://example.com"})
    key = r_create.json()["short_link"].split("/")[-1]

    for path, expected_status in (
        ("/", 200),
        ("/favicon.ico", 200),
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

    favicon = await client.get("/favicon.ico")
    assert favicon.status_code == 200
    assert "attachment" not in favicon.headers.get("content-disposition", "")
    assert "Cache-Control" in favicon.headers

    sitemap = await client.get("/sitemap.xml")
    assert sitemap.status_code == 200
    assert "xml" in sitemap.headers["content-type"]
    assert "https://lru.kr/" in sitemap.text


@pytest.mark.anyio
async def test_metrics_cardinality_and_access_control(client, monkeypatch):
    """Metrics uses route template labels (never raw short keys) and blocks external unauth access"""
    from src.variable import Config

    monkeypatch.setattr(Config, "API_KEY", "secret-key")
    await client.get("/secretKeyProbe1", follow_redirects=False)
    await client.get("/secretKeyProbe2/extra", follow_redirects=False)

    # Local/private client succeeds (e.g. Docker Prometheus)
    metrics_resp = await client.get("/metrics")
    assert metrics_resp.status_code == 200
    text = metrics_resp.text
    assert "lru_kr_requests_total" in text
    assert "/secretKeyProbe1" not in text
    assert "/secretKeyProbe2" not in text
    assert 'endpoint="/{short_key}"' in text
    assert 'endpoint="unmatched"' in text

    # External client via proxy X-Forwarded-For is blocked without token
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
    """Write API enforces per-IP rate limit with X-RateLimit-* and Retry-After headers"""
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
    """AsyncLRUCache.set updates value when key already exists"""
    from src.cache import AsyncLRUCache

    cache = AsyncLRUCache(maxsize=10)
    await cache.set("k", "https://first.example")
    await cache.set("k", "https://second.example")
    assert await cache.get("k") == "https://second.example"


@pytest.mark.anyio
async def test_web_shorten_is_fail_closed_and_honors_type(client, monkeypatch):
    """Web endpoint rejects without a verified token and picks the requested key type"""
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
    """siteverify result must match success, action, and an allowed hostname"""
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
