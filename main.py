import asyncio
import base64
import hmac
import ipaddress
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager

import qrcode.exceptions
import valkey.exceptions
from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import APIKeyHeader
from fastapi.staticfiles import StaticFiles
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import FileResponse
from starlette.routing import Route
from starlette.types import Scope
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from valkey.commands.json.path import Path

from src import (
    HTTP_404,
    AsyncLRUCache,
    Config,
    CustomLink,
    Link,
    LinkQRCODE,
    MetricsMiddleware,
    WebLink,
    generate_emoji_key,
    generate_key,
    generate_number_key,
    generate_qr_code_image,
    get_redis,
    verify_turnstile,
)
from src.mcp_server import mcp
from src.variable import templates

APP_VERSION = "2.0.1"
HTML_CSP = (
    "default-src 'self'; "
    "script-src 'self' https://cdnjs.cloudflare.com https://challenges.cloudflare.com; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "font-src 'self' https://cdn.jsdelivr.net; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "frame-src https://challenges.cloudflare.com; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)
SITEMAP_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
    "  <url>\n"
    "    <loc>https://lru.kr/</loc>\n"
    "  </url>\n"
    "</urlset>\n"
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Mounted apps don't run their own lifespan, so start the MCP session manager here.
    async with mcp.session_manager.run():
        yield


app = FastAPI(
    title="LRU.KR",
    summary="Made By Dev_Nergis(Backend, Frontend), ny64(Frontend)",
    description="LRU.KR is a URL shortening service.",
    version=APP_VERSION,
    lifespan=lifespan,
)

url_cache = AsyncLRUCache(maxsize=10000)


class CachedStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers.setdefault("Cache-Control", "public, max-age=86400")
        return response


app.mount("/static", CachedStaticFiles(directory="static"), name="static")
# Must be registered before /{short_key} so "mcp" isn't treated as a short key.
# Mount() only matches "/mcp/", so route "/mcp" directly. This call also creates
# mcp.session_manager, which the lifespan above starts.
mcp.streamable_http_app(
    stateless_http=True,  # 4 hypercorn workers: no in-process session affinity
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=Config.MCP_ALLOWED_HOSTS,
    ),
)
app.router.routes.append(Route("/mcp", endpoint=mcp.session_manager.asgi_app))

# Middleware runs in reverse registration order; ProxyHeadersMiddleware must be outermost.
# noinspection PyTypeChecker
app.add_middleware(
    CORSMiddleware,
    allow_origins=Config.CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "HEAD", "OPTIONS"],
    allow_headers=["Content-Type", "X-API-KEY"],
)
app.add_middleware(GZipMiddleware)
app.add_middleware(MetricsMiddleware)
app.add_middleware(
    ProxyHeadersMiddleware,
    trusted_hosts=Config.FORWARDED_ALLOW_IPS,
)

api_key_header = APIKeyHeader(name="X-API-KEY")
root_path = Path.root_path()


def _head_or_response(request: Request, response: Response) -> Response:
    if request.method == "HEAD":
        headers = {
            k: v for k, v in response.headers.items() if k.lower() != "content-length"
        }
        if "content-length" in response.headers:
            headers["content-length"] = response.headers["content-length"]
        elif getattr(response, "body", None) is not None:
            headers["content-length"] = str(len(response.body))
        return Response(status_code=response.status_code, headers=headers)
    return response


def get_base_url(request: Request) -> str:
    base = str(request.base_url)
    if (Config.FORCE_HTTPS or request.url.hostname == "lru.kr") and base.startswith(
        "http://"
    ):
        return "https://" + base[len("http://") :]
    return base


_INTERNAL_NETWORKS = [
    ipaddress.ip_network(n)
    for n in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "fc00::/7",
    )
]


def _is_internal_client(host: str | None) -> bool:
    if not host:
        return False
    if host == "testclient":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.is_loopback or ip.is_link_local:
        return True
    # not ip.is_private: py3.14 marks TEST-NET/reserved ranges private; only trust real RFC1918/ULA
    return any(
        ip.version == network.version and ip in network
        for network in _INTERNAL_NETWORKS
    )


def _extract_auth_token(request: Request) -> str | None:
    api_key = request.headers.get("x-api-key")
    if api_key:
        return api_key
    auth = request.headers.get("authorization")
    if auth and auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


async def get_api_key(api_key: str = Depends(api_key_header)):
    if not Config.API_KEY or not hmac.compare_digest(api_key, Config.API_KEY):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API Key"
        )
    return api_key


async def rate_limit(request: Request, response: Response):
    limit = Config.RATE_LIMIT_PER_MINUTE
    if limit <= 0:
        return

    client_host = request.client.host if request.client else "unknown"
    now = int(time.time())
    bucket_key = f"rl:{client_host}:{now // 60}"

    db = await get_redis()
    pipe = db.pipeline()
    pipe.incr(bucket_key)
    pipe.expire(bucket_key, 65)
    pipe.ttl(bucket_key)
    count, _, ttl = await pipe.execute()

    remaining = max(0, limit - int(count))
    response.headers["X-RateLimit-Limit"] = str(limit)
    response.headers["X-RateLimit-Remaining"] = str(remaining)

    if int(count) > limit:
        retry_after = (
            int(ttl) if isinstance(ttl, int) and ttl > 0 else max(1, 60 - (now % 60))
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests",
            headers={
                "Retry-After": str(retry_after),
                "X-RateLimit-Limit": str(limit),
                "X-RateLimit-Remaining": "0",
            },
        )


async def create_short_link(
    key_generator: Callable[[], AsyncGenerator[str]], url: str, base_url: str
):
    key = await anext(key_generator())
    url_hash = base64.b85encode(url.encode()).hex()

    db = await get_redis()
    await db.json().set(key, root_path, {"url": url_hash})

    return {"short_link": base_url + key}


@app.get("/", response_class=HTMLResponse)
@app.head("/", include_in_schema=False)  # HEAD works but stays out of /docs
async def root(request: Request):
    resp = templates.TemplateResponse(
        request,
        "index.html",
        {"version": app.version},
        headers={
            "Cache-Control": "public, max-age=300",
            "Content-Security-Policy": HTML_CSP,
        },
    )
    return _head_or_response(request, resp)


@app.get("/favicon.ico")
@app.head("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse(
        "static/favicon.ico",
        media_type="image/x-icon",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/robots.txt")
@app.head("/robots.txt", include_in_schema=False)
async def robots():
    return FileResponse(
        "static/robots.txt",
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/sitemap.xml")
@app.head("/sitemap.xml", include_in_schema=False)
async def sitemap(request: Request):
    resp = Response(
        content=SITEMAP_XML,
        media_type="application/xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=86400"},
    )
    return _head_or_response(request, resp)


@app.get("/metrics")
async def metrics(request: Request):
    from prometheus_client import REGISTRY, generate_latest

    presented = _extract_auth_token(request)
    if Config.METRICS_TOKEN:
        if not presented or not hmac.compare_digest(presented, Config.METRICS_TOKEN):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden"
            )
    elif not (
        (
            presented
            and Config.API_KEY
            and hmac.compare_digest(presented, Config.API_KEY)
        )
        or _is_internal_client(request.client.host if request.client else None)
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    return Response(
        generate_latest(REGISTRY),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


@app.post("/api/shorten", tags=["Shorten"], dependencies=[Depends(rate_limit)])
async def shorten_link(request: Request, body: Link):
    return await create_short_link(generate_key, body.url, get_base_url(request))


@app.post("/api/shorten/number", tags=["Shorten"], dependencies=[Depends(rate_limit)])
async def shorten_number_link(request: Request, body: Link):
    return await create_short_link(generate_number_key, body.url, get_base_url(request))


@app.post("/api/shorten/emoji", tags=["Shorten"], dependencies=[Depends(rate_limit)])
async def shorten_emoji_link(request: Request, body: Link):
    return await create_short_link(generate_emoji_key, body.url, get_base_url(request))


@app.post(
    "/api/shorten/web",
    tags=["Shorten"],
    dependencies=[Depends(rate_limit)],
    include_in_schema=False,  # frontend-only endpoint, not a public API
)
async def shorten_web_link(request: Request, body: WebLink):
    client_host = request.client.host if request.client else None
    if not await verify_turnstile(body.turnstile_token, client_host, "shorten"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    key_generator = {
        "default": generate_key,
        "emoji": generate_emoji_key,
        "number": generate_number_key,
    }[body.shorten_type]
    return await create_short_link(key_generator, body.url, get_base_url(request))


# noinspection PyUnusedLocal
@app.post(
    "/api/shorten/custom",
    tags=["Shorten"],
    dependencies=[Depends(rate_limit)],
)
async def shorten_custom_link(
    request: Request, body: CustomLink, api_key: str = Depends(get_api_key)
):
    db = await get_redis()
    url_hash = base64.b85encode(body.url.encode()).hex()
    created = await db.json().set(
        body.custom_key, root_path, {"url": url_hash}, nx=True
    )
    if not created:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Custom key already exists"
        )

    return {"short_link": get_base_url(request) + body.custom_key}


@app.post("/api/shorten/qr", tags=["Shorten"], dependencies=[Depends(rate_limit)])
async def generate_qr_code(
    request: Request, body: LinkQRCODE, file: bool | None = None
):
    from src.metrics import cache_hits, cache_misses, qr_generation_duration

    base_url = get_base_url(request)
    qr_cache_key = (
        f"qr:{base_url}:{body.data}:{body.version}:{body.error_correction}:"
        f"{body.box_size}:{body.border}:{body.mask_pattern}"
    )

    db = await get_redis()
    cached_qr = await db.get(qr_cache_key)

    if cached_qr:
        cache_hits.labels(cache_type="qr").inc()
        if file:
            return Response(content=cached_qr, media_type="image/png")
        return HTMLResponse(
            content=f'<img src="data:image/png;base64,{base64.b64encode(cached_qr).decode()}" />'
        )

    cache_misses.labels(cache_type="qr").inc()

    key = await anext(generate_key())

    start_time = time.perf_counter()
    try:
        img_bytes = await asyncio.to_thread(
            generate_qr_code_image,
            base_url + key,
            body.version,
            body.error_correction,
            body.box_size,
            body.border,
            body.mask_pattern,
        )
    except qrcode.exceptions.DataOverflowError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Data too large for the specified QR version",
        ) from exc
    qr_generation_duration.observe(time.perf_counter() - start_time)

    url_hash = base64.b85encode(body.data.encode()).hex()
    await db.json().set(key, root_path, {"url": url_hash})

    img_value = img_bytes.getvalue()
    await db.setex(qr_cache_key, 3600, img_value)

    if file:
        return Response(content=img_value, media_type="image/png")
    return HTMLResponse(
        content=f'<img src="data:image/png;base64,{base64.b64encode(img_value).decode()}" />'
    )


@app.get("/{short_key}", tags=["Redirect"])
@app.head("/{short_key}", include_in_schema=False)
async def redirect_to_original(request: Request, short_key: str):
    from src.metrics import cache_hits, cache_misses

    if not short_key or short_key.startswith("qr:"):
        return _head_or_response(request, HTTP_404(request))

    cached_url = await url_cache.get(short_key)
    if cached_url:
        cache_hits.labels(cache_type="url").inc()
        return RedirectResponse(
            cached_url, headers={"Cache-Control": "public, max-age=300"}
        )

    cache_misses.labels(cache_type="url").inc()

    db = await get_redis()
    try:
        data = await db.json().get(short_key, root_path)
    except valkey.exceptions.ResponseError:
        return _head_or_response(request, HTTP_404(request))

    if not isinstance(data, dict) or "url" not in data:
        return _head_or_response(request, HTTP_404(request))

    try:
        decoded_url = base64.b85decode(bytes.fromhex(data["url"])).decode("utf-8")
    except KeyError, TypeError, ValueError, UnicodeDecodeError:
        return _head_or_response(request, HTTP_404(request))

    await url_cache.set(short_key, decoded_url)
    return RedirectResponse(
        decoded_url, headers={"Cache-Control": "public, max-age=300"}
    )
