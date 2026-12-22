#!/bin/sh
# ruff: noqa: EXE003, D300, D205 -- Standalone Docker entry point.
# fmt: off
'''' 2>/dev/null #
exec uv --quiet --project "$(dirname "$0")" run --frozen --no-sync python3 -P "$0" "$@"
Start the Docker server with optional Discord browser sign-in.
'''
# fmt: on

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, cast, override
from urllib.parse import unquote, urlencode, urlsplit

import base64
import hashlib
import logging
import os
import secrets
import sys
import uuid

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from treekle import from_plain

import httpx2
import jwt

from trackinizer.server.api._deps import get_store
from trackinizer.server.api.app import app as server_app
from trackinizer.server.auth import allowlist_match
from trackinizer.server.notify import tx
from trackinizer.server.server import main as serve
from trackinizer.server.session import set_session_cookie


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Mapping

    from trackinizer.server.config import Config
    from trackinizer.server.store.core import Store


ISSUER: Final = "https://discord.com"
OAUTH: Final = f"{ISSUER}/api/oauth2"
CALLBACK_PATH: Final = "/auth/callback"
STATE_COOKIE: Final = "__Host-trackinizer-discord"
STATE_TTL: Final = 600
PRIVATE_HEADERS: Final = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _config(request: Request) -> Config:
    return cast("Config", cast(FastAPI, request.app).state.config)


def _login_target(target: str) -> str:
    """Allow Trackinizer UI deep links and device approvals."""
    fallback = "/trax/"
    if any(ord(char) < 32 or char == "\\" for char in unquote(target)):
        return fallback
    if not target.startswith("/") or target.startswith("//"):
        return fallback
    path = urlsplit(target).path
    if path in {"/trax", "/auth/device"} or path.startswith("/trax/"):
        return target
    return fallback


@dataclass(frozen=True, slots=True, kw_only=True)
class _Discord:
    client_id: str
    redirect_uri: str

    async def ready(self) -> Response:
        """Advertise the configured login provider."""
        return Response(
            status_code=204,
            headers={**PRIVATE_HEADERS, "X-Login-Provider": "Discord"},
        )

    async def login(self, request: Request) -> Response:
        """Start the Discord authorization request.

        Args:
          request: Browser request with an optional local return path.

        Returns:
          response: Discord redirect and signed login-attempt cookie.

        """
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        params = urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": self.redirect_uri,
                "response_type": "code",
                "scope": "openid identify email",
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge.decode().rstrip("="),
                "code_challenge_method": "S256",
            },
        )
        response = RedirectResponse(
            f"{OAUTH}/authorize?{params}",
            headers=PRIVATE_HEADERS,
        )
        serializer = self._serializer(request)
        response.set_cookie(
            STATE_COOKIE,
            serializer.dumps(
                {
                    "state": state,
                    "nonce": nonce,
                    "verifier": verifier,
                    "next": _login_target(request.query_params.get("next", "")),
                },
            ),
            max_age=STATE_TTL,
            secure=True,
            httponly=True,
            samesite="lax",
        )
        return response

    def _serializer(self, request: Request) -> URLSafeTimedSerializer:
        return URLSafeTimedSerializer(
            _config(request).session_secret,
            salt="trackinizer.discord.state.v1",
        )

    async def callback(self, request: Request) -> Response:
        """Exchange the code and issue a Trackinizer session.

        Args:
          request: Discord callback with the browser's signed attempt cookie.

        Returns:
          response: Local redirect with the new session cookie.

        """
        params = request.query_params
        invalid = HTTPException(
            400,
            "Discord sign-in expired or was cancelled. Start again.",
            headers=PRIVATE_HEADERS,
        )
        try:
            payload = cast(
                object,
                self._serializer(request).loads(
                    request.cookies.get(STATE_COOKIE, ""),
                    max_age=STATE_TTL,
                ),
            )
            attempt = from_plain(payload, dict[str, str])
            state_matches = secrets.compare_digest(
                params.get("state", "").encode(),
                attempt["state"].encode(),
            )
        except (BadSignature, KeyError, TypeError, ValueError):
            raise invalid from None
        code = params.get("code")
        if (
            not state_matches
            or code is None
            or code == ""
            or params.get("iss") != ISSUER
            or not {"nonce", "verifier", "next"}.issubset(attempt)
        ):
            raise invalid

        subject, email = await self._verified_identity(code, attempt)
        user_id, generation = await _sign_in_user(request, subject, email)
        config = _config(request)
        response = RedirectResponse(
            _login_target(attempt["next"]),
            status_code=303,
            headers=PRIVATE_HEADERS,
        )
        response.delete_cookie(STATE_COOKIE, secure=True, httponly=True, samesite="lax")
        set_session_cookie(
            response,
            user_id=user_id,
            generation=generation,
            secret=config.session_secret,
            max_age_seconds=config.session_max_age_seconds,
        )
        return response

    async def _verified_identity(
        self,
        code: str,
        attempt: dict[str, str],
    ) -> tuple[str, str]:
        try:
            async with httpx2.AsyncClient(timeout=10) as client:
                response = (
                    (
                        await client.post(
                            f"{OAUTH}/token",
                            data={
                                "grant_type": "authorization_code",
                                "code": code,
                                "client_id": self.client_id,
                                "redirect_uri": self.redirect_uri,
                                "code_verifier": attempt["verifier"],
                            },
                        )
                    )
                    .raise_for_status()
                    .json()
                )
                tokens = from_plain(response, dict[str, object])
                id_token = from_plain(tokens["id_token"], str)
                access_token = from_plain(tokens["access_token"], str)
                header = cast(
                    "Mapping[str, object]",
                    jwt.get_unverified_header(id_token),
                )
                kid = from_plain(header["kid"], str)
                jwks = (await client.get(f"{OAUTH}/keys")).raise_for_status().json()
                key_set = from_plain(jwks, dict[str, object])
                keys = from_plain(key_set["keys"], list[dict[str, object]])
                key = next(key for key in keys if key.get("kid") == kid)
                claims = cast(
                    "Mapping[str, object]",
                    jwt.decode(
                        id_token,
                        jwt.PyJWK.from_dict(key, algorithm="RS256"),
                        algorithms=["RS256"],
                        audience=self.client_id,
                        issuer=ISSUER,
                        options={
                            "require": ["iss", "aud", "exp", "iat", "sub", "nonce"],
                        },
                    ),
                )
                audience = claims["aud"]
                multiple_audiences = (
                    not isinstance(audience, str)
                    and len(from_plain(audience, list[str])) > 1
                )
                userinfo = (
                    (
                        await client.get(
                            f"{OAUTH}/userinfo",
                            headers={
                                "Authorization": f"Bearer {access_token}",
                            },
                        )
                    )
                    .raise_for_status()
                    .json()
                )
                info = from_plain(userinfo, dict[str, object])
        except (
            httpx2.HTTPError,
            jwt.PyJWTError,
            KeyError,
            StopIteration,
            TypeError,
            ValueError,
        ):
            raise HTTPException(
                502,
                "Could not verify Discord sign-in. Try again.",
                headers=PRIVATE_HEADERS,
            ) from None
        authorized_party = claims.get("azp")
        if (
            claims["nonce"] != attempt["nonce"]
            or (authorized_party is not None and authorized_party != self.client_id)
            or (multiple_audiences and authorized_party is None)
        ):
            raise HTTPException(
                403,
                "Could not verify the Discord sign-in attempt.",
                headers=PRIVATE_HEADERS,
            )
        subject = claims["sub"]
        email = info.get("email")
        if (
            not isinstance(subject, str)
            or not subject
            or len(subject) > 255
            or info.get("sub") != subject
            or info.get("email_verified") is not True
            or not isinstance(email, str)
            or "@" not in email
        ):
            raise HTTPException(
                403,
                "Discord sign-in requires a verified email.",
                headers=PRIVATE_HEADERS,
            )
        return subject, email.lower()


async def _sign_in_user(request: Request, subject: str, email: str) -> tuple[str, int]:
    """Apply the allowlist and bind a Trackinizer account to one Discord subject."""
    store = get_store(request)
    denied = HTTPException(
        403,
        "This Discord account cannot sign in.",
        headers=PRIVATE_HEADERS,
    )
    async with store.engine.acquire() as conn, tx(conn):
        role = await allowlist_match(conn, email=email)
        if role is None:
            raise denied
        # Serialize first sign-ins so user creation and subject binding commit together.
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext($1))",
            f"discord-login:{email}",
        )
        row = await conn.fetchrow(
            "SELECT id, status, google_sub, session_generation FROM users "
            "WHERE lower(email) = $1 FOR UPDATE",
            email,
        )
        if row is None:
            row = await conn.fetchrow(
                "INSERT INTO users (id, email, name, role, status) "
                "VALUES ($1, $2, $3, $4, 'active') "
                "RETURNING id, status, google_sub, session_generation",
                uuid.uuid4(),
                email,
                email.split("@", 1)[0],
                role,
            )
            if row is None:
                raise denied
            await store.access_policy.on_user(conn, email=email, role=role)
        if row["status"] != "active" or row["google_sub"] is not None:
            raise denied
        uid = row["id"]
        generation = row["session_generation"]
        if not isinstance(generation, int):
            raise denied
        await conn.execute(
            "INSERT INTO docker_discord_identities (user_id, subject) "
            "VALUES ($1, $2) ON CONFLICT DO NOTHING",
            uid,
            subject,
        )
        bound_subject = await conn.fetchval(
            "SELECT subject FROM docker_discord_identities WHERE user_id = $1",
            uid,
        )
        if bound_subject != subject:
            raise denied
        await conn.execute(
            "UPDATE users SET last_login = clock_timestamp() WHERE id = $1",
            uid,
        )
        return str(uid), generation


def main() -> int:
    """Configure the optional provider and start Trackinizer.

    Returns:
      status: Exit code from the Trackinizer server.

    """
    client_id = os.environ.get("TRACKINIZER_DISCORD_CLIENT_ID", "")
    origin = os.environ.get("TRACKINIZER_PUBLIC_ORIGIN", "")
    if not client_id and not origin:
        return serve()
    url = urlsplit(origin)
    if not (
        client_id.isascii()
        and client_id.isdecimal()
        and url.scheme == "https"
        and url.hostname is not None
        and url.hostname != ""
        and origin == f"https://{url.netloc}"
        and url.username is None
        and url.password is None
    ):
        raise SystemExit(
            "Discord requires a client ID and an HTTPS origin without a path.",
        )
    if os.environ.get("TRACKINIZER_NO_AUTH") == "1" or "--no-auth" in sys.argv:
        raise SystemExit("Set TRACKINIZER_NO_AUTH=0 to enable Discord sign-in.")
    if not (
        os.environ.get("TRACKINIZER_SESSION_SECRET", "")
        or os.environ.get("TRACKINIZER_SESSION_SECRET_FILE", "").strip()
    ):
        key_path = "/var/lib/trackinizer/data/session-secret"
        os.environ["TRACKINIZER_SESSION_SECRET_FILE"] = key_path
    _attach_discord(
        server_app,
        _Discord(client_id=client_id, redirect_uri=origin + CALLBACK_PATH),
    )
    logging.getLogger("uvicorn.access").addFilter(_OmitCallbackQuery())
    return serve()


def _attach_discord(app: FastAPI, provider: _Discord) -> None:
    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def with_discord(application: FastAPI) -> AsyncGenerator[None]:
        async with lifespan(application):
            store = cast("Store", application.state.store)
            async with store.engine.acquire() as conn, tx(conn):
                await conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext('trackinizer-docker-discord-schema'))",
                )
                await conn.execute(
                    "CREATE TABLE IF NOT EXISTS docker_discord_identities ("
                    "user_id UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, "
                    "subject TEXT NOT NULL UNIQUE)",
                )
            yield

    app.router.lifespan_context = with_discord
    app.add_api_route("/auth/login/ready", provider.ready, include_in_schema=False)
    app.add_api_route("/auth/login", provider.login, include_in_schema=False)
    app.add_api_route(CALLBACK_PATH, provider.callback, include_in_schema=False)


class _OmitCallbackQuery(logging.Filter):
    @override
    def filter(self, record: logging.LogRecord) -> bool:
        """Remove OAuth query parameters from Uvicorn access log records."""
        if isinstance(record.args, tuple) and len(record.args) == 5:
            address, method, target, protocol, status = record.args
            if isinstance(target, str) and target.partition("?")[0] == CALLBACK_PATH:
                record.args = (address, method, CALLBACK_PATH, protocol, status)
        return True


if __name__ == "__main__":
    raise SystemExit(main())
# vim: ft=python
