"""Browser sessions: the refresh token in an HttpOnly cookie, never in JavaScript (C12).

Why
---
The web dashboard used to receive the refresh token in the JSON body and keep it, with the
access token, in localStorage. Any script that runs in the page (one XSS bug, one
compromised dependency) could read both and replay them from anywhere until the login's
absolute deadline. In cookie mode:

* the refresh token is set as an HttpOnly, Secure, SameSite=Strict cookie scoped to
  ``/api/v1/auth`` - unreadable by script, sent only to the authentication endpoints, never
  on cross-site requests - and is no longer present in any response body;
* the access token (15 minutes) is returned in the body and kept in memory by the client
  only. XSS can still act inside the open page while it runs; it can no longer take a
  long-lived credential away.

CSRF
----
A cookie the browser attaches by itself must not let another site drive the endpoints that
read it (refresh, logout) or plant one (login, MFA, OAuth: login CSRF). Cookie mode
therefore requires, on every request that sets or reads the cookie:

1. the custom request header ``X-GuildDesk-Auth: cookie``. It is not CORS-safelisted, so a
   cross-origin page must pass a preflight, which only the configured origins pass; plain
   HTML forms cannot send it at all. Without it the cookie is never read;
2. an ``Origin`` header equal to one of the allowed origins (exact match);
3. ``Sec-Fetch-Site``, when the browser sends it, of ``same-origin`` or ``same-site``.
Plus SameSite=Strict on the cookie itself. Allowed origins are the web app's origin
(WEB_APP_BASE_URL) and CORS_ALLOWED_ORIGINS; the web app and the API must be same-site.

OAuth
-----
The OAuth state is bound to the browser that started the flow by a nonce in the HttpOnly
cookie ``gd_oauth`` (SameSite=Lax, path ``/api/v1/auth/oauth2``, 10 minutes); the state
carries only its hash. The web app has no OAuth sign-in yet: this binding is tested at the
API level only, and no end-to-end browser OAuth flow exists or has been verified.

Compatibility
-------------
Clients that do not send the header (mobile apps, scripts, the Discord bot, older web
builds) keep the JSON-body contract unchanged. A cookie-mode refresh may also carry a body
token once, so an old localStorage session can be migrated into the cookie.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from urllib.parse import urlsplit

from fastapi import Request, Response

from app.identity.application.dtos import AuthTokens
from app.platform_core.api.cors import browser_origins
from app.platform_core.configuration.settings import PlatformSettings, get_settings
from app.platform_core.errors.api_exceptions import ForbiddenError
from app.platform_core.shared_kernel.utils import utcnow

AUTH_MODE_HEADER = "X-GuildDesk-Auth"
COOKIE_MODE = "cookie"
REFRESH_COOKIE_PATH = "/api/v1/auth"
OAUTH_COOKIE_PATH = "/api/v1/auth/oauth2"
OAUTH_BINDING_MAX_AGE_SECONDS = 600  # the OAuth state's own lifetime
_TRUSTED_FETCH_SITES = frozenset({"same-origin", "same-site"})


class CrossSiteRequestRefusedError(ForbiddenError):
    def __init__(self) -> None:
        super().__init__("Cross-site request refused")


@dataclass(frozen=True, slots=True)
class BrowserSessionPolicy:
    allowed_origins: frozenset[str]
    secure: bool
    samesite: str

    @property
    def cookie_name(self) -> str:
        # The __Secure- prefix makes browsers refuse the cookie unless it is Secure and set
        # over HTTPS, so it cannot be planted or overwritten from plain HTTP.
        return "__Secure-gd_refresh" if self.secure else "gd_refresh"

    @property
    def oauth_cookie_name(self) -> str:
        return "__Secure-gd_oauth" if self.secure else "gd_oauth"


def _origin(url: str) -> str:
    parts = urlsplit(url.strip())
    return f"{parts.scheme}://{parts.netloc}".lower()


def policy_from_settings(settings: PlatformSettings) -> BrowserSessionPolicy:
    # Same list as CORS (platform_core/api/cors.py), plus the web app's own origin.
    origins = set(
        browser_origins(
            configured=[str(settings.web_app_base_url), *settings.cors_allowed_origins],
            environment=settings.environment,
        )
    )
    return BrowserSessionPolicy(
        allowed_origins=frozenset(origins),
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
    )


@lru_cache
def _configured_policy() -> BrowserSessionPolicy:
    return policy_from_settings(get_settings())


def get_policy() -> BrowserSessionPolicy:
    return _configured_policy()


def is_cookie_mode(request: Request) -> bool:
    return request.headers.get(AUTH_MODE_HEADER, "").strip().lower() == COOKIE_MODE


def assert_trusted_browser_request(request: Request, policy: BrowserSessionPolicy) -> None:
    origin = request.headers.get("origin")
    if not origin or _origin(origin) not in policy.allowed_origins:
        raise CrossSiteRequestRefusedError()
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is not None and fetch_site.lower() not in _TRUSTED_FETCH_SITES:
        raise CrossSiteRequestRefusedError()


def cookie_mode(request: Request) -> bool:
    """True if this request uses cookie mode, after the CSRF checks passed; False for the
    unchanged JSON-body contract. Raises CrossSiteRequestRefusedError on a failed check."""
    if not is_cookie_mode(request):
        return False
    assert_trusted_browser_request(request, get_policy())
    return True


def read_refresh_cookie(request: Request) -> str | None:
    return request.cookies.get(get_policy().cookie_name) or None


def set_refresh_cookie(response: Response, tokens: AuthTokens) -> None:
    policy = get_policy()
    expires_at: datetime | None = tokens.refresh_token_expires_at
    max_age = None
    if expires_at is not None:
        max_age = max(0, int((expires_at - utcnow()).total_seconds()))
    response.set_cookie(
        key=policy.cookie_name,
        value=tokens.refresh_token,
        max_age=max_age,
        path=REFRESH_COOKIE_PATH,
        secure=policy.secure,
        httponly=True,
        samesite=policy.samesite,
    )


def clear_refresh_cookie(response: Response) -> None:
    policy = get_policy()
    response.delete_cookie(
        key=policy.cookie_name,
        path=REFRESH_COOKIE_PATH,
        secure=policy.secure,
        httponly=True,
        samesite=policy.samesite,
    )


# --- OAuth flow binding (review finding M3) -------------------------------------------------
# The nonce that binds an OAuth state to the browser that started the flow. HttpOnly (script
# never sees it), Secure, path-scoped to the OAuth endpoints, and SameSite=Lax rather than
# Strict: it must still be sent if a deployment lets the provider's redirect (a cross-site
# top-level navigation) land on a page that posts the callback in the same navigation.


def set_oauth_binding_cookie(response: Response, binding: str) -> None:
    policy = get_policy()
    response.set_cookie(
        key=policy.oauth_cookie_name,
        value=binding,
        max_age=OAUTH_BINDING_MAX_AGE_SECONDS,
        path=OAUTH_COOKIE_PATH,
        secure=policy.secure,
        httponly=True,
        samesite="lax",
    )


def read_oauth_binding_cookie(request: Request) -> str | None:
    return request.cookies.get(get_policy().oauth_cookie_name) or None


def clear_oauth_binding_cookie(response: Response) -> None:
    policy = get_policy()
    response.delete_cookie(
        key=policy.oauth_cookie_name,
        path=OAUTH_COOKIE_PATH,
        secure=policy.secure,
        httponly=True,
        samesite="lax",
    )
