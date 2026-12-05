"""Authenticated Streamable HTTP transport for the Trackinizer MCP."""

from __future__ import annotations

from contextvars import ContextVar
from typing import TYPE_CHECKING
from uuid import UUID

import re

from mcp.server.transport_security import (
    TransportSecurityMiddleware,
    TransportSecuritySettings,
)
from starlette.requests import Request
from starlette.responses import Response

import anyio
import uvicorn

from trackinizer.client.client import Client, server_url
from trackinizer.client.errors import ClientError
from trackinizer.mcp.server import make_server


if TYPE_CHECKING:
    from collections.abc import Sequence

    from starlette.types import ASGIApp, Receive, Scope, Send

    from trackinizer.mcp.groups import ToolGroup


_ENDPOINT = "/mcp"
_LOCAL_HOSTS = (
    "localhost",
    "localhost:*",
    "127.0.0.1",
    "127.0.0.1:*",
    "[::1]",
    "[::1]:*",
)
_BEARER = re.compile(r"Bearer +([A-Za-z0-9._~+/-]+={0,2})", re.IGNORECASE | re.ASCII)


def _unauthorized() -> Response:
    return Response(
        "A valid Trackinizer API token is required.",
        status_code=401,
        headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
    )


def _validated_key(client: Client) -> bool:
    profile = client.get("/api/me/profile")
    key_id = profile.get("api_key_id") if isinstance(profile, dict) else None
    if not isinstance(key_id, str):
        # In no-auth mode the profile endpoint answers 200 as a synthetic admin
        # even if the supplied bearer is bogus. It has no authenticated key ID.
        return False
    try:
        return UUID(key_id).int != 0
    except ValueError:
        return False


def make_http_app(
    upstream: str,
    *,
    allowed_hosts: Sequence[str] = (),
    allowed_origins: Sequence[str] = (),
    allow_writes: bool = False,
    groups: tuple[ToolGroup, ...] = (),
) -> ASGIApp:
    """Expose the shared tools at /mcp with a validated client per HTTP request.

    Args:
      upstream: Fixed Trackinizer API base URL.
      allowed_hosts: Additional Host values accepted from a reverse proxy.
      allowed_origins: Explicit browser origins allowed at the endpoint.
      allow_writes: Advertise writes. The upstream enforces each token's role.
      groups: Extra tool groups to advertise.

    Returns:
      app: The authenticated Streamable HTTP ASGI application.

    """
    base_url = server_url(upstream, "upstream")
    current_client = ContextVar[Client]("trackinizer_mcp_request_client")
    settings = TransportSecuritySettings(
        allowed_hosts=[*_LOCAL_HOSTS, *allowed_hosts],
        allowed_origins=list(allowed_origins),
    )
    security = TransportSecurityMiddleware(settings)
    app = make_server(
        current_client.get, allow_writes=allow_writes, groups=groups
    ).streamable_http_app(
        streamable_http_path=_ENDPOINT,
        stateless_http=True,
        json_response=True,
        transport_security=settings,
        max_request_body_size=1024 * 1024,
    )

    async def authenticated(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        request = Request(scope, receive)
        if request.url.path != _ENDPOINT:
            await Response(status_code=404)(scope, receive, send)
            return
        origins = request.headers.getlist("origin")
        if origins and (len(origins) != 1 or not origins[0]):
            await Response(status_code=403)(scope, receive, send)
            return
        rejected = await security.validate_request(request)
        if rejected is not None:
            await rejected(scope, receive, send)
            return
        headers = request.headers.getlist("authorization")
        match = (
            _BEARER.fullmatch(headers[0])
            if len(headers) == 1 and len(headers[0]) < 512
            else None
        )
        if match is None:
            await _unauthorized()(scope, receive, send)
            return
        with Client(base_url, api_key=match[1]) as client:
            try:
                verified = await anyio.to_thread.run_sync(_validated_key, client)
            except ClientError as exc:
                if exc.status_code == 401:
                    rejected = _unauthorized()
                elif exc.status_code == 403:
                    rejected = Response("Trackinizer denied access.", status_code=403)
                else:
                    rejected = Response(
                        "Trackinizer authentication unavailable.", status_code=503
                    )
                await rejected(scope, receive, send)
                return
            if not verified:
                await _unauthorized()(scope, receive, send)
                return
            binding = current_client.set(client)
            try:
                await app(scope, receive, send)
            finally:
                current_client.reset(binding)

    return authenticated


def serve_http(
    upstream: str,
    *,
    host: str,
    port: int,
    allowed_hosts: Sequence[str] = (),
    allowed_origins: Sequence[str] = (),
    allow_writes: bool = False,
    groups: tuple[ToolGroup, ...] = (),
) -> None:
    """Listen for Streamable HTTP connections with Trackinizer bearer auth.

    Args:
      upstream: Fixed Trackinizer API base URL.
      host: Local listen address.
      port: Local listen port.
      allowed_hosts: Additional accepted Host values.
      allowed_origins: Accepted browser origins.
      allow_writes: Advertise write tools.
      groups: Extra tool groups to advertise.

    """
    app = make_http_app(
        upstream,
        allow_writes=allow_writes,
        groups=groups,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
    )
    uvicorn.run(app, host=host, port=port)
