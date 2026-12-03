# MCP 링크 단축 (`/mcp`) Design

- **Date:** 2026-12-03
- **Status:** Approved

## Intent & Why

AI 에이전트가 MCP(Model Context Protocol)를 통해 LRU.KR으로 링크를 단축할 수 있게 한다.
에이전트가 기존 HTTP API를 직접 호출하는 대신 표준 MCP 도구를 사용하면 된다.

## Goals

- `POST /mcp` 에서 streamable-HTTP MCP 서버를 노출한다.
- 도구 `shorten_link(url: str) -> str` 하나를 제공한다. 입력은 원본 URL, 반환은 단축 URL.
- 단축 동작은 기존 `/api/shorten`과 동일: `create_short_link(generate_key, url, base_url)`.
- URL 검증은 기존 `validate_http_url`(`Link`)을 그대로 재사용 (http/https만, 내부 IP 차단, 2048자).
- rate limit은 기존 `rate_limit` (per-IP, `RATE_LIMIT_PER_MINUTE`, 429)을 재사용한다.
- base URL은 들어온 요청에서 `get_base_url`로 유도한다 (`FORCE_HTTPS`, lru.kr 대응).
- `/mcp`가 `/{short_key}` 리다이렉트 라우트와 충돌하지 않는다. `mcp`를 `RESERVED_KEYS`에 추가.
- MCP transport DNS-rebinding/Host 보호를 적절히 설정한다 (lru.kr 프로덕션 + 로컬).

## Non-goals / Anti-goals

- 커스텀 키(`/api/shorten/custom`) 노출 안 함. (기존대로 API key 필요한 별도 API.)
- 이모지/숫자 단축 변형, QR 생성 도구 안 함.
- MCP 전용 인증 추가 안 함. (기존 `/api/shorten`과 동일 수준: 무인증 + rate limit.)
- 기존 HTTP API 동작 변경 안 함.

## Constraints

- Python >=3.14, uv 사용.
- FastAPI + Starlette. 기존 lifespan 없음 → MCP session manager용 lifespan 추가 필요.
- Starlette 라우트 순서: `/mcp` 마운트를 `/{short_key}` **전에** 등록.
- 마운트된 sub-app의 lifespan은 실행되지 않음 → 최상위 FastAPI lifespan에서 `mcp.session_manager.run()` 진입.
- 테스트는 FakeValkey fixture 사용.

## Approaches

1. **공식 `mcp` SDK를 `/mcp`에 streamable-HTTP로 마운트** — `uv add mcp`, `MCPServer`/`FastMCP`, 도구 1개, 기존 함수 재사용. **선택.**
   - 기각: **`fastapi-mcp`** — FastAPI 엔드포인트 자동 노출, 노출 범위 제한 필요, 제어권 낮음.
   - 기각: **MCP JSON-RPC 직접 구현** — 의존성은 없지만 프로토콜(initialize/notifications/tools/list/tools/call/SSE) 위험.

## Decided

- `src/mcp_server.py` 신규, `app.mount("/mcp", mcp.streamable_http_app(streamable_http_path="/", transport_security=...))`.
- `streamable_http_path="/"` + `Mount("/mcp", ...)` → 공개 경로 `/mcp`.
- transport security: `TransportSecuritySettings(...)`. (설치된 SDK 버전의 필드명 확인 후 확정.)
- 도구 `shorten_link`, `ctx`로 요청 접근, rate limit + base URL + 검증 재사용.

## Left to Builder

- 설치된 `mcp` 버전의 정확한 import/API (`MCPServer` vs `FastMCP`, `@mcp.tool` 형태, `Context`, `TransportSecuritySettings` 필드).
- transport security 허용 host 소스 (lru.kr, localhost, 테스트). 
