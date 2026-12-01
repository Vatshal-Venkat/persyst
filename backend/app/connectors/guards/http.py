"""SSRF-guarded HTTP for customer-supplied URLs (REST APIs, OpenAPI specs, MCP servers).

Every request made through `guarded_client()` goes through `PinnedTransport`, which:
- allows only https (http only when `connector_allow_http` is on, dev/tests),
- resolves the host with `resolve_target` and rejects private/metadata/denied addresses,
- connects to the pinned IP (no DNS rebinding) while TLS still verifies the real hostname
  (SNI + certificate check use the original host),
- never follows redirects (the client is built with follow_redirects=False; callers treat
  3xx as an error),
- and re-checks on every request, so a client can't be steered to another host later.

Response size is capped by `read_capped()`; engines must read bodies through it.
"""

from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.connectors.guards.network import (
    BlockedTarget,
    ResolvedTarget,
    UnresolvableTarget,
    denied_networks,
    resolve_target,
)
from app.core.config import Settings

USER_AGENT = "Persyst/0.1 (+read-only data assistant)"


class UrlNotAllowed(Exception):
    """User-safe reason why a URL can't be used."""


class ResponseTooLarge(Exception):
    pass


def check_url(url: str, settings: Settings) -> httpx.URL:
    """Static checks on a customer URL (scheme, no credentials, no fragments)."""
    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, TypeError) as exc:
        raise UrlNotAllowed("That isn't a valid URL.") from exc
    if parsed.scheme not in ("https", "http"):
        raise UrlNotAllowed("Only https:// URLs are supported.")
    if parsed.scheme == "http" and not settings.connector_allow_http:
        raise UrlNotAllowed("Only https:// URLs are allowed.")
    if not parsed.host:
        raise UrlNotAllowed("The URL needs a host name.")
    if parsed.userinfo:
        raise UrlNotAllowed("Don't put credentials in the URL; use the credential fields.")
    if parsed.fragment:
        raise UrlNotAllowed("The URL can't contain a '#' fragment.")
    return parsed


class PinnedTransport(httpx.AsyncBaseTransport):
    def __init__(self, settings: Settings, *, inner: httpx.AsyncBaseTransport | None = None):
        self._settings = settings
        self._inner = inner or httpx.AsyncHTTPTransport(retries=0)
        self._resolved: dict[tuple[str, int], ResolvedTarget] = {}

    async def _resolve(self, host: str, port: int) -> ResolvedTarget:
        key = (host, port)
        if key not in self._resolved:
            try:
                self._resolved[key] = await resolve_target(
                    host,
                    port,
                    allow_private=self._settings.connector_allow_private_hosts,
                    extra_denied=denied_networks(self._settings.connector_denied_cidrs),
                    dns_timeout=self._settings.connector_timeout_seconds,
                )
            except BlockedTarget as exc:
                raise UrlNotAllowed(
                    f"Blocked: {exc}. Persyst only connects to public addresses."
                ) from None
            except UnresolvableTarget:
                raise UrlNotAllowed(f"Couldn't find a server called {host}.") from None
        return self._resolved[key]

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        check_url(str(url), self._settings)
        port = url.port or (443 if url.scheme == "https" else 80)
        target = await self._resolve(url.host, port)
        ip = target.pinned_ip
        ip_host = f"[{ip}]" if isinstance(ipaddress.ip_address(ip), ipaddress.IPv6Address) else ip
        # Connect to the pinned IP; Host header + SNI keep the real name (TLS verifies it).
        request.url = url.copy_with(host=ip_host.strip("[]"))
        request.headers["Host"] = url.netloc.decode("ascii")
        if url.scheme == "https":
            request.extensions = {**request.extensions, "sni_hostname": url.host}
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


def guarded_client(
    settings: Settings,
    *,
    headers: dict[str, str] | None = None,
    timeout: float | None = None,
    inner: httpx.AsyncBaseTransport | None = None,
    **kwargs: Any,
) -> httpx.AsyncClient:
    """An httpx client that can only reach allowed public hosts. `inner` is for tests
    (e.g. respx / httpx.MockTransport); the guard still runs in front of it."""
    return httpx.AsyncClient(
        transport=PinnedTransport(settings, inner=inner),
        follow_redirects=False,
        timeout=httpx.Timeout(timeout or settings.http_timeout_seconds),
        headers={"User-Agent": USER_AGENT, **(headers or {})},
        trust_env=False,  # never pick up proxies/certs from the environment
        **kwargs,
    )


async def read_capped(response: httpx.Response, max_bytes: int) -> bytes:
    """Read a streamed response body, failing once it exceeds max_bytes."""
    declared = response.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > max_bytes:
        raise ResponseTooLarge(f"response is larger than {max_bytes // 1024} KB")
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > max_bytes:
            raise ResponseTooLarge(f"response is larger than {max_bytes // 1024} KB")
        chunks.append(chunk)
    return b"".join(chunks)


def display_url(url: str | httpx.URL) -> str:
    """URL without query secrets for display (credentials are never in URLs we build, but
    API-key-in-query auth would be): keeps path, drops values of auth-like query params."""
    parts = urlsplit(str(url))
    if not parts.query:
        return parts.path or "/"
    shown = []
    for pair in parts.query.split("&"):
        key = pair.split("=", 1)[0]
        lowered = key.lower()
        if any(word in lowered for word in ("key", "token", "secret", "password", "sig")):
            shown.append(f"{key}=****")
        else:
            shown.append(pair)
    return f"{parts.path}?{'&'.join(shown)}"
