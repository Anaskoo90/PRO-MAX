"""Authentication + OAuth2/OIDC HTTP routes."""

from __future__ import annotations

import contextlib
from uuid import UUID

from fastapi import Depends, Request, Response
from fastapi.responses import JSONResponse

from app.identity.application.authentication import AuthenticationService, OAuth2LoginService
from app.identity.application.dtos import AuthTokens, LoginResult
from app.identity.domain.exceptions import SessionNotFoundError
from app.identity.presentation import browser_session, deps
from app.identity.presentation.schemas import (
    LoginRequest,
    LogoutRequest,
    MfaChallengeResponse,
    OAuth2AuthorizationUrlResponse,
    OAuth2CallbackRequest,
    RefreshTokenRequest,
    SessionResponse,
    TokenResponse,
)
from app.platform_core.api.client_ip import get_client_ip
from app.platform_core.api.responses import DataResponse
from app.platform_core.api.versioning import versioned_router
from app.platform_core.errors.handlers import _handle_guilddesk_error
from app.platform_core.security.token import TokenClaims
from app.platform_core.shared_kernel.exceptions import GuildDeskError
from app.platform_core.api.path_ids import path_uuid

router = versioned_router(version="v1", tags=["authentication"])


def token_response(tokens: AuthTokens, response: Response, *, cookie: bool) -> TokenResponse:
    """Cookie mode: the refresh token goes into the HttpOnly cookie and nowhere else."""
    if cookie:
        browser_session.set_refresh_cookie(response, tokens)
    return TokenResponse(
        access_token=tokens.access_token,
        refresh_token=None if cookie else tokens.refresh_token,
        token_type=tokens.token_type,
        expires_in_seconds=tokens.expires_in_seconds,
    )


async def end_replaced_cookie_login(
    http_request: Request, service: AuthenticationService, *, cookie: bool
) -> None:
    """Review finding L3: a new login in cookie mode replaces the browser's cookie, so the login
    that cookie held can no longer be used from this browser - end it instead of leaving a live
    refresh token behind. Possession-based (only the family of the token this browser presented),
    so it cannot touch other devices or other users. Called only after the new login succeeded."""
    if not cookie:
        return
    previous = browser_session.read_refresh_cookie(http_request)
    if previous is None:
        return
    # Already gone (rotated, revoked, user removed): nothing left to end.
    with contextlib.suppress(GuildDeskError):
        await service.logout(raw_refresh_token=previous)


def _login_result_response(
    result: LoginResult, response: Response, *, cookie: bool
) -> TokenResponse | MfaChallengeResponse:
    if result.tokens is not None:
        return token_response(result.tokens, response, cookie=cookie)
    assert result.mfa_challenge_token is not None
    return MfaChallengeResponse(
        mfa_challenge_token=result.mfa_challenge_token,
        available_factors=list(result.mfa_available_factors),
    )


@router.post("/auth/login", response_model=None)
async def login(
    request: LoginRequest,
    http_request: Request,
    response: Response,
    service: AuthenticationService = Depends(deps.get_authentication_service),
) -> TokenResponse | MfaChallengeResponse:
    cookie = browser_session.cookie_mode(http_request)  # CSRF checks before anything else
    client_ip = get_client_ip(http_request)
    result = await service.login(
        org_id=request.org_id,
        org_slug=request.org_slug,
        email=request.email,
        password=request.password,
        ip_address=client_ip,
        device_info={"user_agent": http_request.headers.get("user-agent", "")},
        remember_me=request.remember_me,
    )
    if result.tokens is not None:
        await end_replaced_cookie_login(http_request, service, cookie=cookie)
    return _login_result_response(result, response, cookie=cookie)


@router.post("/auth/refresh", response_model=DataResponse[TokenResponse])
async def refresh_token(
    http_request: Request,
    response: Response,
    request: RefreshTokenRequest | None = None,
    service: AuthenticationService = Depends(deps.get_authentication_service),
) -> DataResponse[TokenResponse] | JSONResponse:
    cookie = browser_session.cookie_mode(http_request)
    client_ip = get_client_ip(http_request)
    body_token = request.refresh_token if request is not None else None
    if not cookie:
        # JSON-body contract: the cookie is never read without the cookie-mode header.
        if body_token is None:
            raise SessionNotFoundError()
        tokens = await service.refresh(raw_refresh_token=body_token, ip_address=client_ip)
        return DataResponse(data=token_response(tokens, response, cookie=False))
    # Cookie mode. The cookie always wins (review finding L2): a body token is only used to
    # migrate an old stored session when the browser holds no cookie yet, so a request body
    # can never switch the browser to another account.
    raw_token = browser_session.read_refresh_cookie(http_request) or body_token
    try:
        if raw_token is None:
            raise SessionNotFoundError()
        tokens = await service.refresh(raw_refresh_token=raw_token, ip_address=client_ip)
    except GuildDeskError as error:
        # The cookie's session is unusable (rotated, revoked, expired, suspended...): send the
        # error and drop the cookie, so the browser stops presenting a dead credential.
        error_response = await _handle_guilddesk_error(http_request, error)
        browser_session.clear_refresh_cookie(error_response)
        return error_response
    return DataResponse(data=token_response(tokens, response, cookie=True))


@router.post("/auth/logout", status_code=204)
async def logout(
    http_request: Request,
    response: Response,
    request: LogoutRequest | None = None,
    service: AuthenticationService = Depends(deps.get_authentication_service),
) -> None:
    cookie = browser_session.cookie_mode(http_request)
    raw_token = request.refresh_token if request is not None else None
    if cookie:
        raw_token = raw_token or browser_session.read_refresh_cookie(http_request)
        browser_session.clear_refresh_cookie(response)
    if raw_token is not None:
        await service.logout(raw_refresh_token=raw_token)


@router.get("/auth/sessions", response_model=DataResponse[list[SessionResponse]])
async def list_sessions(
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: AuthenticationService = Depends(deps.get_authentication_service),
) -> DataResponse[list[SessionResponse]]:
    sessions = await service.list_sessions(
        user_id=claims.subject_user_id, current_session_id=claims.session_id,
    )
    return DataResponse(
        data=[
            SessionResponse(
                id=s.id,
                device_label=s.device_label,
                ip_address=s.ip_address,
                created_at=s.created_at,
                expires_at=s.expires_at,
                is_current=s.is_current,
            )
            for s in sessions
        ]
    )


@router.delete("/auth/sessions/{session_id}", status_code=204)
async def revoke_session(
    session_id: str,
    claims: TokenClaims = Depends(deps.get_current_user_claims),
    service: AuthenticationService = Depends(deps.get_authentication_service),
) -> None:
    await service.revoke_session(user_id=claims.subject_user_id, session_id=path_uuid(session_id))


@router.get(
    "/auth/oauth2/{provider}/authorize",
    response_model=DataResponse[OAuth2AuthorizationUrlResponse],
)
async def oauth2_authorize(
    provider: str,
    org_id: UUID,
    http_request: Request,
    response: Response,
    service: OAuth2LoginService = Depends(deps.get_oauth2_login_service),
) -> DataResponse[OAuth2AuthorizationUrlResponse]:
    url, state, binding = service.build_authorization_url(provider_key=provider, org_id=org_id)
    # Only the opt-in header is required here, not the Origin checks: this endpoint reads no
    # credential, and the nonce it sets is fresh and server-generated, so even a cross-site
    # request cannot plant a value an attacker knows. (A same-origin GET carries no Origin.)
    if browser_session.is_cookie_mode(http_request):
        browser_session.set_oauth_binding_cookie(response, binding)
        binding_for_body = None
    else:
        binding_for_body = binding
    return DataResponse(
        data=OAuth2AuthorizationUrlResponse(
            authorization_url=url, state=state, binding=binding_for_body
        )
    )


@router.post(
    "/auth/oauth2/{provider}/callback",
    response_model=DataResponse[TokenResponse | MfaChallengeResponse],
)
async def oauth2_callback(
    provider: str,
    request: OAuth2CallbackRequest,
    http_request: Request,
    response: Response,
    service: OAuth2LoginService = Depends(deps.get_oauth2_login_service),
    auth_service: AuthenticationService = Depends(deps.get_authentication_service),
) -> DataResponse[TokenResponse | MfaChallengeResponse]:
    cookie = browser_session.cookie_mode(http_request)
    client_ip = get_client_ip(http_request)
    if cookie:
        # Only the cookie proves which browser started the flow; a body value is never used in
        # cookie mode (an attacker knows the binding of a flow it started itself).
        binding = browser_session.read_oauth_binding_cookie(http_request)
        browser_session.clear_oauth_binding_cookie(response)  # applied when the login succeeds
    else:
        binding = request.binding
    result = await service.login_with_callback(
        provider_key=provider,
        code=request.code,
        state=request.state,
        binding=binding,
        ip_address=client_ip,
        device_info={"user_agent": http_request.headers.get("user-agent", "")},
    )
    if result.tokens is not None:
        await end_replaced_cookie_login(http_request, auth_service, cookie=cookie)
    return DataResponse(data=_login_result_response(result, response, cookie=cookie))
