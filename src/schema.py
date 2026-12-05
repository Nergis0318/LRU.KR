import ipaddress
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator

MAX_URL_LENGTH = 2048
RESERVED_KEYS = frozenset(
    {
        "api",
        "docs",
        "redoc",
        "openapi.json",
        "metrics",
        "mcp",
        "robots.txt",
        "favicon.ico",
        "sitemap.xml",
        "static",
    }
)
_CUSTOM_KEY_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def validate_http_url(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("URL must not be empty")
    if len(raw) > MAX_URL_LENGTH:
        raise ValueError(f"URL must be at most {MAX_URL_LENGTH} characters")
    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in raw):
        raise ValueError("URL must not contain whitespace or control characters")

    parsed = urlsplit(raw)
    if (
        parsed.scheme.lower() not in ("http", "https")
        or not parsed.netloc
        or not parsed.hostname
    ):
        raise ValueError("Only valid http and https URLs are allowed")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Userinfo is not allowed in URL")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid port in URL") from exc

    host = parsed.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise ValueError("Local or internal hostnames are not allowed")

    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return raw

    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    ):
        raise ValueError("Private or reserved IP addresses are not allowed")
    return raw


class Link(BaseModel):
    url: str

    @field_validator("url")
    @classmethod
    def check_url(cls, value: str) -> str:
        return validate_http_url(value)


class WebLink(Link):
    turnstile_token: str | None = Field(default=None, alias="cf-turnstile-response")
    shorten_type: Literal["default", "emoji", "number"] = "default"


class CustomLink(Link):
    custom_key: str

    @field_validator("custom_key")
    @classmethod
    def check_custom_key(cls, value: str) -> str:
        if not value or len(value) > 64:
            raise ValueError("Custom key must be between 1 and 64 characters")
        if value in {".", ".."} or value.lower().startswith("qr:"):
            raise ValueError("Invalid custom key")
        if not _CUSTOM_KEY_RE.fullmatch(value):
            raise ValueError("Custom key contains unsupported characters")
        if value.lower() in RESERVED_KEYS:
            raise ValueError("Custom key is reserved")
        return value


class LinkQRCODE(BaseModel):
    data: str
    version: int | None = Field(default=1, ge=1, le=40)
    error_correction: int | None = Field(default=0, ge=0, le=3)
    box_size: int | None = Field(default=10, ge=1, le=50)
    border: int | None = Field(default=4, ge=0, le=10)
    mask_pattern: int | None = Field(default=0, ge=0, le=7)

    @field_validator("data")
    @classmethod
    def check_data_url(cls, value: str) -> str:
        return validate_http_url(value)
