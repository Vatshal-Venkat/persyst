"""HTTP calls for the REST engine: always through the SSRF-guarded client, auth injected
from the decrypted secret, bounded Retry-After, capped bodies, user-safe errors."""

from __future__ import annotations

import asyncio
import json
import re
import ssl
from dataclasses import dataclass
from typing import Any

import httpx

from app.connectors.engines.rest.models import RestConfig, RestSecret
from app.connectors.guards.http import (
    ResponseTooLarge,
    UrlNotAllowed,
    check_url,
    guarded_client,
    read_capped,
)
from app.connectors.sdk import ConnectorError, SourceContext

MAX_RETRY_AFTER_SECONDS = 5.0
ERROR_BODY_CHARS = 200


@dataclass
class HttpResult:
    status: int
    headers: httpx.Headers
    body: Any  # parsed JSON


def cfg_of(ctx: SourceContext) -> RestConfig:
    cfg = ctx.config
    assert isinstance(cfg, RestConfig)  # noqa: S101
    return cfg


def secret_of(ctx: SourceContext) -> RestSecret:
    secret = ctx.secret
    assert isinstance(secret, RestSecret)  # noqa: S101
    return secret


def _reveal(value: Any) -> str | None:
    return value.get_secret_value() if value is not None else None


def check_base_url(ctx: SourceContext) -> str:
    """The source's base URL, checked against settings and the preset's pattern."""
    cfg = cfg_of(ctx)
    try:
        check_url(cfg.base_url, ctx.settings)
    except UrlNotAllowed as exc:
        raise ConnectorError(str(exc), stage="url") from None
    spec = (ctx.preset.spec if ctx.preset else {}) or {}
    pattern = spec.get("base_url_pattern")
    if pattern and not re.fullmatch(pattern, cfg.base_url):
        hint = spec.get("base_url_hint") or "Check the base URL."
        raise ConnectorError(f"That URL doesn't look right. {hint}", stage="url")
    return cfg.base_url


def auth_parts(ctx: SourceContext) -> tuple[dict[str, str], dict[str, str], httpx.Auth | None]:
    """(headers, query params, httpx auth) for the configured auth type."""
    cfg, secret = cfg_of(ctx), secret_of(ctx)
    missing = ConnectorError("Credentials are missing for this authentication type.", stage="auth")
    if cfg.auth_type == "none":
        return {}, {}, None
    if cfg.auth_type == "bearer":
        token = _reveal(secret.token)
        if not token:
            raise missing
        return {"Authorization": f"Bearer {token}"}, {}, None
    if cfg.auth_type == "basic":
        user, password = _reveal(secret.username), _reveal(secret.password)
        if not user or not password:
            raise missing
        return {}, {}, httpx.BasicAuth(user, password)
    key = _reveal(secret.api_key)
    if not key or not cfg.api_key_name:
        raise missing
    if cfg.auth_type == "api_key_header":
        return {cfg.api_key_name: key}, {}, None
    return {}, {cfg.api_key_name: key}, None


def static_headers(ctx: SourceContext) -> dict[str, str]:
    spec = (ctx.preset.spec if ctx.preset else {}) or {}
    return {"Accept": "application/json", **spec.get("headers", {}), **cfg_of(ctx).headers}


def transport(ctx: SourceContext) -> httpx.AsyncBaseTransport | None:
    inner = ctx.extras.get("http_transport")
    return inner if isinstance(inner, httpx.AsyncBaseTransport) else None


class RestClient:
    """One guarded client per tool call / test / discovery run."""

    def __init__(self, ctx: SourceContext) -> None:
        self.ctx = ctx
        self.base_url = check_base_url(ctx)
        auth_headers, self.auth_query, auth = auth_parts(ctx)
        self._client = guarded_client(
            ctx.settings,
            headers={**static_headers(ctx), **auth_headers},
            inner=transport(ctx),
            auth=auth,
        )

    async def __aenter__(self) -> RestClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def request(
        self,
        method: str,
        path: str,
        params: list[tuple[str, Any]],
        *,
        json_body: Any = None,
        allow_error: bool = False,
    ) -> HttpResult:
        """Send one request (auth query params added here, never shown). Raises
        ConnectorError on transport problems and, unless allow_error, on non-2xx."""
        url = self.base_url + path
        all_params = [*params, *self.auth_query.items()]
        for attempt in range(2):
            status, headers, raw = await self._send(method, url, all_params, json_body)
            if status in (429, 503) and attempt == 0:
                delay = _retry_after(headers)
                if delay is not None:
                    await asyncio.sleep(delay)
                    continue
            break
        if 300 <= status < 400:
            raise ConnectorError(
                f"The API answered with a redirect (HTTP {status}); redirects aren't followed. "
                "Check the base URL.",
                stage="network",
            )
        if not 200 <= status < 300:
            if allow_error:
                return HttpResult(status, headers, _json_or_none(raw))
            raise ConnectorError(self._error_message(status, headers, raw), stage="query")
        if not raw.strip():
            return HttpResult(status, headers, None)
        try:
            body = json.loads(raw)
        except ValueError:
            raise ConnectorError("The API didn't return JSON.", stage="query") from None
        return HttpResult(status, headers, body)

    async def _send(
        self, method: str, url: str, params: list[tuple[str, Any]], json_body: Any
    ) -> tuple[int, httpx.Headers, bytes]:
        try:
            async with self._client.stream(
                method, url, params=params, json=json_body if method == "POST" else None
            ) as resp:
                raw = await read_capped(resp, self.ctx.settings.http_max_response_bytes)
                return resp.status_code, resp.headers, raw
        except UrlNotAllowed as exc:
            raise ConnectorError(str(exc), stage="url") from None
        except ResponseTooLarge as exc:
            raise ConnectorError(f"The API {exc}; narrow the request.", stage="query") from None
        except httpx.TimeoutException:
            raise ConnectorError("The API didn't answer in time.", stage="network") from None
        except httpx.HTTPError as exc:
            if _is_tls(exc):
                raise ConnectorError(
                    "Couldn't establish a secure (TLS) connection; check the certificate.",
                    stage="network",
                ) from None
            raise ConnectorError(
                f"Couldn't reach the API ({type(exc).__name__}).", stage="network"
            ) from None

    def _error_message(self, status: int, headers: httpx.Headers, raw: bytes) -> str:
        if status == 401:
            msg = "The API rejected the credentials (HTTP 401)."
        elif status == 403 and headers.get("x-ratelimit-remaining") == "0":
            msg = "The API's rate limit was reached (HTTP 403). Try again later."
        elif status == 403:
            msg = "Access denied (HTTP 403): the credentials can't read this."
        elif status == 404:
            msg = "Not found (HTTP 404)."
        elif status == 429:
            msg = "The API's rate limit was reached (HTTP 429). Try again later."
        else:
            msg = f"The API returned HTTP {status}."
        snippet = _snippet(self.ctx.scrub(raw[: ERROR_BODY_CHARS * 20].decode("utf-8", "replace")))
        if snippet and status != 401:
            msg += f" Details: {snippet}"
        return self.ctx.scrub(msg)


def _retry_after(headers: httpx.Headers) -> float | None:
    value = headers.get("retry-after", "").strip()
    if value.isdigit() and float(value) <= MAX_RETRY_AFTER_SECONDS:
        return float(value)
    return None


def _json_or_none(raw: bytes) -> Any:
    try:
        return json.loads(raw) if raw.strip() else None
    except ValueError:
        return None


def _snippet(raw: str) -> str:
    """A short, single-line excerpt of an error body (already scrubbed of secrets)."""
    body = _json_or_none(raw.encode())
    text: str
    if isinstance(body, dict):
        parts = [
            body.get(k) for k in ("message", "error", "errorMessages", "errors", "detail", "title")
        ]
        found = next((p for p in parts if p), None)
        text = json.dumps(found, ensure_ascii=False) if not isinstance(found, str) else found
        if found is None:
            text = ""
    else:
        text = raw
    text = " ".join(text.split())
    return text[:ERROR_BODY_CHARS] + ("…" if len(text) > ERROR_BODY_CHARS else "")


def _is_tls(exc: BaseException) -> bool:
    seen: BaseException | None = exc
    for _ in range(5):
        if seen is None:
            return False
        if isinstance(seen, ssl.SSLError) or "CERTIFICATE" in str(seen).upper():
            return True
        seen = seen.__cause__ or seen.__context__
    return False
