"""Start the Docker server with optional Discord browser sign-in."""

# ruff: noqa: INP001

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING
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

import httpx2
import jwt

from trackinizer.server.api._deps import get_store
from trackinizer.server.auth import allowlist_match
from trackinizer.server.notify import tx
from trackinizer.server.server import (
    app as server_app,
    main as serve,
)
from trackinizer.server.session import set_session_cookie


if TYPE_CHECKING:
    from collections.abc import AsyncIterator


ISSUER = "https://discord.com"
OAUTH = f"{ISSUER}/api/oauth2"
CALLBACK_PATH = "/auth/callback"
STATE_COOKIE = "__Host-trackinizer-discord"
STATE_TTL = 600
PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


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


@dataclass(frozen=True)
class _Discord:
    client_id: str
    redirect_uri: str

    async def ready(self) -> Response:
        """Advertise the configured login provider."""
        return Response(
            status_code=204, headers={**PRIVATE_HEADERS, "X-Login-Provider": "Discord"}
        )

    async def login(self, request: Request) -> Response:
        """Start the Discord authorization request."""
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
            }
        )
        response = RedirectResponse(
            f"{OAUTH}/authorize?{params}", headers=PRIVATE_HEADERS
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
                }
            ),
            max_age=STATE_TTL,
            secure=True,
            httponly=True,
            samesite="lax",
        )
        return response

    def _serializer(self, request: Request) -> URLSafeTimedSerializer:
        return URLSafeTimedSerializer(
            request.app.state.config.session_secret,
            salt="trackinizer.discord.state.v1",
        )

    async def callback(self, request: Request) -> Response:
        """Exchange the code and issue a Trackinizer session."""
        params = request.query_params
        try:
            attempt = self._serializer(request).loads(
                request.cookies.get(STATE_COOKIE, ""),
                max_age=STATE_TTL,
            )
            state_matches = secrets.compare_digest(
                params.get("state", "").encode(), attempt["state"].encode()
            )
        except BadSignature:
            state_matches = False
        code = params.get("code")
        if not state_matches or not code or params.get("iss") != ISSUER:
            raise HTTPException(
                400,
                "Discord sign-in expired or was cancelled. Start again.",
                headers=PRIVATE_HEADERS,
            )

        subject, email = await self._verified_identity(code, attempt)
        user_id, generation = await _sign_in_user(request, subject, email)
        config = request.app.state.config
        response = RedirectResponse(
            _login_target(attempt["next"]), status_code=303, headers=PRIVATE_HEADERS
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
        self, code: str, attempt: dict[str, str]
    ) -> tuple[str, str]:
        try:
            async with httpx2.AsyncClient(timeout=10) as client:
                tokens = (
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
                id_token = tokens["id_token"]
                kid = jwt.get_unverified_header(id_token)["kid"]
                keys = (
                    (await client.get(f"{OAUTH}/keys"))
                    .raise_for_status()
                    .json()["keys"]
                )
                key = next(key for key in keys if key.get("kid") == kid)
                claims = jwt.decode(
                    id_token,
                    jwt.PyJWK.from_dict(key, algorithm="RS256").key,
                    algorithms=["RS256"],
                    audience=self.client_id,
                    issuer=ISSUER,
                    options={"require": ["iss", "aud", "exp", "iat", "sub", "nonce"]},
                )
                info = (
                    (
                        await client.get(
                            f"{OAUTH}/userinfo",
                            headers={
                                "Authorization": f"Bearer {tokens['access_token']}",
                            },
                        )
                    )
                    .raise_for_status()
                    .json()
                )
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
            or (
                isinstance(claims["aud"], list)
                and len(claims["aud"]) > 1
                and authorized_party is None
            )
        ):
            raise HTTPException(
                403,
                "Could not verify the Discord sign-in attempt.",
                headers=PRIVATE_HEADERS,
            )
        if not isinstance(info, dict):
            raise HTTPException(
                502,
                "Could not verify Discord sign-in. Try again.",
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
        403, "This Discord account cannot sign in.", headers=PRIVATE_HEADERS
    )
    async with store.engine.acquire() as conn, tx(conn):
        role = await allowlist_match(conn, email=email)
        if role is None:
            raise denied
        # Serialize first sign-ins so user creation and subject binding commit together.
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext($1))", f"discord-login:{email}"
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
            await store.access_policy.on_user(conn, email=email, role=role)
        if row["status"] != "active" or row["google_sub"] is not None:
            raise denied
        uid = row["id"]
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
            "UPDATE users SET last_login = clock_timestamp() WHERE id = $1", uid
        )
        return str(uid), row["session_generation"]


def _attach_discord(app: FastAPI, provider: _Discord) -> None:
    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def with_discord(application: FastAPI) -> AsyncIterator[object]:
        async with lifespan(application) as state:
            async with application.state.store.engine.acquire() as conn, tx(conn):
                await conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext('trackinizer-docker-discord-schema'))",
                )
                await conn.execute(
                    "CREATE TABLE IF NOT EXISTS docker_discord_identities ("
                    "user_id UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, "
                    "subject TEXT NOT NULL UNIQUE)",
                )
            yield state

    app.router.lifespan_context = with_discord
    app.add_api_route("/auth/login/ready", provider.ready, include_in_schema=False)
    app.add_api_route("/auth/login", provider.login, include_in_schema=False)
    app.add_api_route(CALLBACK_PATH, provider.callback, include_in_schema=False)


class _OmitCallbackQuery(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        """Remove OAuth query parameters from Uvicorn access log records."""
        if isinstance(record.args, tuple) and len(record.args) == 5:
            address, method, target, protocol, status = record.args
            if isinstance(target, str) and target.partition("?")[0] == CALLBACK_PATH:
                record.args = (address, method, CALLBACK_PATH, protocol, status)
        return True


def main() -> int:
    """Configure the optional provider and start Trackinizer."""
    client_id = os.environ.get("TRACKINIZER_DISCORD_CLIENT_ID", "")
    origin = os.environ.get("TRACKINIZER_PUBLIC_ORIGIN", "")
    if not client_id and not origin:
        return serve()
    url = urlsplit(origin)
    if not (
        client_id.isascii()
        and client_id.isdecimal()
        and url.scheme == "https"
        and url.hostname
        and origin == f"https://{url.netloc}"
        and url.username is None
        and url.password is None
    ):
        raise SystemExit(
            "Discord requires a client ID and an HTTPS origin without a path."
        )
    if os.environ.get("TRACKINIZER_NO_AUTH") == "1" or "--no-auth" in sys.argv:
        raise SystemExit("Set TRACKINIZER_NO_AUTH=0 to enable Discord sign-in.")
    if not (
        os.environ.get("TRACKINIZER_SESSION_SECRET")
        or os.environ.get("TRACKINIZER_SESSION_SECRET_FILE", "").strip()
    ):
        key_path = "/var/lib/trackinizer/data/session-secret"
        os.environ["TRACKINIZER_SESSION_SECRET_FILE"] = key_path
    _attach_discord(server_app, _Discord(client_id, origin + CALLBACK_PATH))
    logging.getLogger("uvicorn.access").addFilter(_OmitCallbackQuery())
    return serve()


if __name__ == "__main__":
    sys.exit(main())
