"""MCP server exposing link shortening to AI agents at /mcp."""

from fastapi import HTTPException, Request, Response
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .schema import validate_http_url

mcp = MCPServer(
    "lru-kr",
    instructions="Shorten http/https URLs with LRU.KR.",
)


@mcp.tool()
async def shorten_link(url: str, ctx: Context) -> str:
    """Shorten a URL to an lru.kr short link and return it."""
    # Imported here because main imports this module while defining the app.
    from main import create_short_link, generate_key, get_base_url, rate_limit

    try:
        validate_http_url(url)
    except ValueError as exc:
        raise ToolError(f"Invalid URL: {exc}") from exc

    request = ctx.request_context.request
    if not isinstance(request, Request):
        raise ToolError("No HTTP request context available")
    try:
        await rate_limit(request, Response())
    except HTTPException as exc:
        retry_after = (exc.headers or {}).get("Retry-After", "60")
        raise ToolError(f"Rate limit exceeded. Retry after {retry_after}s") from exc

    result = await create_short_link(generate_key, url, get_base_url(request))
    return result["short_link"]
