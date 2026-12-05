import httpx

from .variable import Config

SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
MAX_TOKEN_LENGTH = 2048


async def verify_turnstile(
    token: str | None, remoteip: str | None, expected_action: str
) -> bool:
    if not Config.TURNSTILE_SECRET or not Config.TURNSTILE_HOSTNAMES:
        return False
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
        return False

    data = {"secret": Config.TURNSTILE_SECRET, "response": token}
    if remoteip:
        data["remoteip"] = remoteip

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(SITEVERIFY_URL, data=data)
        if response.status_code != 200:
            return False
        result = response.json()
    except (httpx.HTTPError, ValueError):
        return False

    return (
        result.get("success") is True
        and result.get("action") == expected_action
        and result.get("hostname") in Config.TURNSTILE_HOSTNAMES
    )
