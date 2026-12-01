"""Short-lived MCP client sessions whose HTTP traffic all goes through `guarded_client`.

The `mcp` SDK speaks `httpx2`, while our SSRF guard is an `httpx` transport. `GuardedBridge`
is an httpx2 transport that re-sends every request through the guarded httpx client, so
every hop gets the SSRF check, IP pinning, no automatic redirects and a response size cap.
It also remembers what went wrong (blocked URL, HTTP 401, oversized body), because the SDK
wraps transport errors in its own exceptions.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import Any

import httpx
import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp_types import Implementation

from app.connectors.engines.mcp.models import McpConfig, McpSecret
from app.connectors.guards.http import ResponseTooLarge, UrlNotAllowed, check_url, guarded_client
from app.connectors.sdk import ConnectorError, SourceContext

CLIENT_INFO = Implementation(name="persyst", version="0.1")
# Request headers we don't forward: the guarded client sets its own (Host is pinned,
# body length recomputed, our User-Agent, and plain-text bodies so the size cap is real).
_DROP_REQUEST = frozenset(
    {"host", "content-length", "transfer-encoding", "user-agent", "accept-encoding", "connection"}
)
_DROP_RESPONSE = frozenset({"content-length", "content-encoding", "transfer-encoding"})

# Tests inject an inner httpx transport (ASGI app / mock) here via ctx.extras.
INNER_TRANSPORT_KEY = "http_transport"


class _CappedBody(httpx2.AsyncByteStream):
    def __init__(self, response: httpx.Response, bridge: GuardedBridge) -> None:
        self._response = response
        self._bridge = bridge

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._response.aiter_bytes():
            self._bridge.received += len(chunk)
            if self._bridge.received > self._bridge.max_bytes:
                exc = ResponseTooLarge(
                    f"The MCP server sent more than {self._bridge.max_bytes // 1024} KB."
                )
                self._bridge.error = self._bridge.error or exc
                raise httpx2.ReadError(str(exc))
            yield chunk

    async def aclose(self) -> None:
        await self._response.aclose()


class GuardedBridge(httpx2.AsyncBaseTransport):
    """httpx2 transport → guarded httpx client. Byte cap is per session (all responses)."""

    def __init__(self, client: httpx.AsyncClient, max_bytes: int) -> None:
        self._client = client
        self.max_bytes = max_bytes
        self.received = 0
        self.error: Exception | None = None  # first guard/size failure, user-safe message
        self.responded = False  # got at least one HTTP response
        self.status: int | None = None  # last non-2xx status

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        body = await request.aread()
        headers = [
            (k, v) for k, v in request.headers.multi_items() if k.lower() not in _DROP_REQUEST
        ]
        outgoing = self._client.build_request(
            request.method, str(request.url), headers=headers, content=body
        )
        try:
            response = await self._client.send(outgoing, stream=True)
        except UrlNotAllowed as exc:
            self.error = self.error or exc
            raise httpx2.ConnectError(str(exc)) from None
        except httpx.TimeoutException:
            raise httpx2.ReadTimeout("timed out") from None
        except httpx.HTTPError as exc:
            raise httpx2.ConnectError(type(exc).__name__) from None
        self.responded = True
        if response.status_code >= 300:
            self.status = response.status_code
        return httpx2.Response(
            response.status_code,
            headers=[
                (k, v) for k, v in response.headers.multi_items() if k.lower() not in _DROP_RESPONSE
            ],
            stream=_CappedBody(response, self),
            request=request,
        )

    async def aclose(self) -> None:
        await self._client.aclose()


def auth_headers(ctx: SourceContext) -> dict[str, str]:
    cfg, secret = ctx.config, ctx.secret
    assert isinstance(cfg, McpConfig) and isinstance(secret, McpSecret)  # noqa: S101
    headers: dict[str, str] = {}
    if ctx.preset is not None:
        headers.update(ctx.preset.spec.get("headers") or {})
    if cfg.auth_type == "none":
        return headers
    if secret.token is None:
        raise ConnectorError("This server needs a token, but none is saved.", stage="initialize")
    token = secret.token.get_secret_value()
    if cfg.auth_type == "bearer":
        headers["Authorization"] = f"Bearer {token}"
    else:
        assert cfg.header_name  # noqa: S101 (validated by McpConfig)
        headers[cfg.header_name] = token
    return headers


class McpConnection:
    """One short-lived MCP session for a test, discovery or tool call."""

    def __init__(self, ctx: SourceContext) -> None:
        self.ctx = ctx
        self.bridge: GuardedBridge | None = None

    @contextlib.asynccontextmanager
    async def open(self) -> AsyncIterator[Client]:
        ctx = self.ctx
        cfg = ctx.config
        assert isinstance(cfg, McpConfig)  # noqa: S101
        try:
            check_url(cfg.url, ctx.settings)
        except UrlNotAllowed as exc:
            raise ConnectorError(str(exc), stage="url") from None
        timeout = ctx.settings.http_timeout_seconds
        inner: Any = ctx.extras.get(INNER_TRANSPORT_KEY)
        guarded = guarded_client(ctx.settings, headers=auth_headers(ctx), inner=inner)
        self.bridge = GuardedBridge(guarded, ctx.settings.http_max_response_bytes)
        http = httpx2.AsyncClient(
            transport=self.bridge, timeout=httpx2.Timeout(timeout), follow_redirects=False
        )
        transport = streamable_http_client(
            cfg.url, http_client=http, max_sse_event_size=ctx.settings.http_max_response_bytes
        )
        client = Client(
            transport, cache=None, read_timeout_seconds=timeout, client_info=CLIENT_INFO
        )
        async with http, client:
            yield client

    def explain(self, exc: BaseException, *, default_stage: str = "initialize") -> ConnectorError:
        """Turn whatever the SDK raised into a user-safe ConnectorError with a stage."""
        if isinstance(exc, ConnectorError):
            return exc
        ctx = self.ctx
        bridge = self.bridge
        leaf = _first_leaf(exc)
        if bridge is not None and bridge.error is not None:
            stage = "url" if isinstance(bridge.error, UrlNotAllowed) else default_stage
            return ConnectorError(ctx.scrub(str(bridge.error)), stage=stage)
        if isinstance(leaf, TimeoutError):
            return ConnectorError("The MCP server didn't answer in time.", stage=default_stage)
        if bridge is not None and not bridge.responded:
            return ConnectorError(
                "Couldn't connect to the MCP server (network or TLS error).", stage="connect"
            )
        if bridge is not None and bridge.status in (401, 403):
            return ConnectorError(
                f"The MCP server rejected the credentials (HTTP {bridge.status}).",
                stage="initialize",
            )
        if isinstance(leaf, MCPError):
            msg = cap_text(str(leaf.error.message), 300)
            return ConnectorError(
                ctx.scrub(f"The MCP server returned an error: {msg}"), stage=default_stage
            )
        if bridge is not None and bridge.status is not None:
            return ConnectorError(
                f"The MCP server answered with HTTP {bridge.status}.", stage=default_stage
            )
        return ConnectorError(
            f"The MCP server sent an unexpected response ({type(leaf).__name__}).",
            stage=default_stage,
        )


def _first_leaf(exc: BaseException) -> BaseException:
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def cap_text(text: str, limit: int) -> str:
    cleaned = "".join(c if c.isprintable() or c in "\n\t" else " " for c in text)
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"
