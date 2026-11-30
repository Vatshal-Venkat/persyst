"""Session cookies. Access + refresh are httpOnly; the CSRF cookie is readable by the SPA,
which echoes it in the X-CSRF-Token header on state-changing requests (double submit)."""

from __future__ import annotations

from fastapi import Response

from app.core.config import Settings

ACCESS_COOKIE = "persyst_access"
REFRESH_COOKIE = "persyst_refresh"
CSRF_COOKIE = "persyst_csrf"
CSRF_HEADER = "x-csrf-token"
REFRESH_COOKIE_PATH = "/api/v1/auth"


def set_session_cookies(
    response: Response, settings: Settings, *, access: str, refresh: str, csrf: str
) -> None:
    common = {"secure": settings.cookie_secure, "domain": settings.cookie_domain}
    response.set_cookie(
        ACCESS_COOKIE,
        access,
        max_age=settings.access_token_ttl_seconds,
        httponly=True,
        samesite="lax",
        path="/",
        **common,  # type: ignore[arg-type]
    )
    response.set_cookie(
        REFRESH_COOKIE,
        refresh,
        max_age=settings.refresh_token_ttl_seconds,
        httponly=True,
        samesite="strict",
        path=REFRESH_COOKIE_PATH,
        **common,  # type: ignore[arg-type]
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf,
        max_age=settings.refresh_token_ttl_seconds,
        httponly=False,
        samesite="lax",
        path="/",
        **common,  # type: ignore[arg-type]
    )


def clear_session_cookies(response: Response, settings: Settings) -> None:
    for name, path in (
        (ACCESS_COOKIE, "/"),
        (REFRESH_COOKIE, REFRESH_COOKIE_PATH),
        (CSRF_COOKIE, "/"),
    ):
        response.delete_cookie(
            name, path=path, domain=settings.cookie_domain, secure=settings.cookie_secure
        )
