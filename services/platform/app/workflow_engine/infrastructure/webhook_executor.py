"""
HTTP-based implementation of WebhookExecutorPort — the EXECUTE_WEBHOOK
workflow action. No other bounded context has needed outbound HTTP before,
so this is a new, self-contained capability introduced within Workflow
Engine's own infrastructure (not a Platform Core change) — the same kind
of first-use-introduces-the-infra precedent Tasks set for JobScheduler and
Boards set for the daily burndown job.

SSRF protection is enforced at two points:

* ``_assert_allowed_url`` - a cheap pre-flight on the URL itself (scheme,
  credentials, port, blocked names, IP literals), with no DNS lookup;
* ``PinnedPublicTransport`` (webhook_egress.py) - the authoritative check,
  inside ``connect_tcp``: one DNS resolution, every answer vetted, and the
  socket opened to the vetted IP literal. See that module for why the
  check must live at connect time (DNS rebinding).
"""

from __future__ import annotations

import ssl
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.platform_core.shared_kernel.constants import TIMEOUT_EXTERNAL_SECONDS
from app.workflow_engine.domain.exceptions import WebhookExecutionFailedError
from app.workflow_engine.domain.webhook_destination import (
    ALLOWED_WEBHOOK_PORTS,
    WebhookDestinationRejected,
    validate_webhook_url,
)
from app.workflow_engine.infrastructure.webhook_egress import (
    AddressResolver,
    PinnedPublicNetworkBackend,
    PinnedPublicTransport,
    WebhookDestinationRefusedError,
    resolve_addresses,
)

# A short connect budget (DNS + TCP + TLS handshake each count against it)
# bounds how long a probe of an unresponsive address can hold the caller.
WEBHOOK_CONNECT_TIMEOUT_SECONDS = 5.0

_REFUSED_MESSAGE = "Webhook destination is not permitted"


class HttpxWebhookExecutor:
    def __init__(
        self,
        *,
        timeout_seconds: float = TIMEOUT_EXTERNAL_SECONDS,
        connect_timeout_seconds: float = WEBHOOK_CONNECT_TIMEOUT_SECONDS,
        address_resolver: AddressResolver = resolve_addresses,
        network_backend: PinnedPublicNetworkBackend | None = None,
        tls_verify: ssl.SSLContext | bool = True,
    ) -> None:
        self._timeout = httpx.Timeout(
            timeout_seconds, connect=min(connect_timeout_seconds, timeout_seconds)
        )
        if network_backend is None:
            network_backend = PinnedPublicNetworkBackend(resolver=address_resolver)
        self._network_backend = network_backend
        self._tls_verify = tls_verify

    async def execute(self, *, url: str, payload: dict[str, Any]) -> None:
        self._assert_allowed_url(url)
        transport = PinnedPublicTransport(backend=self._network_backend, verify=self._tls_verify)
        try:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=self._timeout,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                async with client.stream("POST", url, json=payload) as response:
                    response.raise_for_status()
        except httpx.HTTPError as exc:
            if isinstance(exc.__cause__, WebhookDestinationRefusedError):
                raise WebhookExecutionFailedError(_REFUSED_MESSAGE) from exc
            raise WebhookExecutionFailedError("Webhook request failed") from exc

    @staticmethod
    def _assert_allowed_url(url: str) -> None:
        try:
            validate_webhook_url(url)
        except WebhookDestinationRejected as exc:
            raise WebhookExecutionFailedError(_REFUSED_MESSAGE) from exc
        # The request is sent by httpx, so its parser must agree with the
        # policy's on what the host and port are; any disagreement is refused.
        try:
            parsed = httpx.URL(url)
            httpx_host = parsed.host.rstrip(".").lower()
            split = urlsplit(url)
        except (TypeError, ValueError, UnicodeError, httpx.InvalidURL) as exc:
            raise WebhookExecutionFailedError("Webhook URL is invalid") from exc
        policy_host = (split.hostname or "").rstrip(".")
        if policy_host != httpx_host:
            try:
                policy_host = policy_host.encode("idna").decode("ascii")
            except UnicodeError:
                policy_host = ""
        if (
            parsed.scheme != "https"
            or parsed.userinfo
            or policy_host != httpx_host
            or (parsed.port or 443) not in ALLOWED_WEBHOOK_PORTS
            or (parsed.port or 443) != (split.port or 443)
        ):
            raise WebhookExecutionFailedError(_REFUSED_MESSAGE)
