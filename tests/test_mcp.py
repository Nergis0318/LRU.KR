import json

import pytest
from httpx import ASGITransport, AsyncClient

from main import app

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


def _payload(response):
    if "application/json" in response.headers.get("content-type", ""):
        return response.json()
    data = [
        line[5:].strip()
        for line in response.text.splitlines()
        if line.startswith("data:")
    ]
    return json.loads(data[-1])


async def _call_tool(client, url):
    init = await client.post(
        "/mcp",
        headers=MCP_HEADERS,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
    )
    assert init.status_code == 200, init.text
    headers = dict(MCP_HEADERS)
    if session := init.headers.get("mcp-session-id"):
        headers["mcp-session-id"] = session

    await client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    response = await client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "shorten_link", "arguments": {"url": url}},
        },
    )
    assert response.status_code == 200, response.text
    return _payload(response)["result"]


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session")
async def mcp_client():
    # The MCP session manager can only be started once, so keep the lifespan
    # (and the client) alive for the whole test session.
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        yield client


@pytest.mark.anyio
async def test_mcp_shorten_link_uses_same_logic_as_api(mcp_client):
    result = await _call_tool(mcp_client, "https://example.com/page")

    assert result["isError"] is False
    short_link = result["content"][0]["text"]
    assert short_link.startswith("http://test/")

    redirect = await mcp_client.get(f"/{short_link.rsplit('/', 1)[1]}")
    assert redirect.status_code in (302, 307)
    assert redirect.headers["location"] == "https://example.com/page"


@pytest.mark.anyio
async def test_mcp_shorten_link_rejects_invalid_url(mcp_client):
    result = await _call_tool(mcp_client, "ftp://example.com")

    assert result["isError"] is True
    assert "Invalid URL" in result["content"][0]["text"]
