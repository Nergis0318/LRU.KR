import os
import socket

import emoji
import valkey.asyncio as valkey
from dotenv import load_dotenv
from fastapi.templating import Jinja2Templates

load_dotenv()

templates = Jinja2Templates(directory="templates")

emoji_list = tuple(e for e in emoji.EMOJI_DATA if len(e) == 1)


def _split_csv(value: str | None, default: str) -> list[str]:
    raw = value if value is not None else default
    return [item.strip() for item in raw.split(",") if item.strip()]


class Config:
    DB = os.environ.get("DB")
    API_KEY = os.environ.get("API_KEY")
    METRICS_TOKEN = os.environ.get("METRICS_TOKEN")
    CORS_ORIGINS = _split_csv(os.environ.get("CORS_ORIGINS"), "https://lru.kr")
    FORWARDED_ALLOW_IPS = _split_csv(
        os.environ.get("FORWARDED_ALLOW_IPS"),
        "127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7",
    )
    RATE_LIMIT_PER_MINUTE = int(os.environ.get("RATE_LIMIT_PER_MINUTE", "60"))
    MCP_ALLOWED_HOSTS = _split_csv(
        os.environ.get("MCP_ALLOWED_HOSTS"),
        "lru.kr,localhost:*,127.0.0.1:*,[::1]:*,test",
    )
    FORCE_HTTPS = os.environ.get("FORCE_HTTPS", "").lower() in ("1", "true", "yes")
    TURNSTILE_SECRET = os.environ.get("TURNSTILE_SECRET")
    TURNSTILE_HOSTNAMES = _split_csv(os.environ.get("TURNSTILE_HOSTNAMES"), "")


db_pool: valkey.ConnectionPool | None = None


def get_db_pool() -> valkey.ConnectionPool:
    global db_pool
    if db_pool is None:
        if not Config.DB:
            raise RuntimeError("DB environment variable is not configured")
        db_pool = valkey.ConnectionPool.from_url(
            Config.DB,
            max_connections=50,
            socket_keepalive=True,
            socket_keepalive_options={
                socket.TCP_KEEPIDLE: 60,
                socket.TCP_KEEPINTVL: 10,
                socket.TCP_KEEPCNT: 3,
            },
            retry_on_timeout=True,
            health_check_interval=30,
        )
    return db_pool
