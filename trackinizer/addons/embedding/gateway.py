"""Private relay for a fixed embeddings API. Only this process holds its key."""

from __future__ import annotations

from typing import TYPE_CHECKING

import os

from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Route

import httpx2

from trackinizer.addons.embedding.model import EmbeddingUnavailableError
from trackinizer.addons.embedding.remote import _auth_headers, _validate_url
from trackinizer.addons.embedding.remote_deployment import provider_endpoint


if TYPE_CHECKING:
    from starlette.requests import Request


def make_gateway(endpoint: str, *, key_env: str) -> Starlette:
    """Relay only POST /embeddings, with no caller-controlled upstream or headers.

    Args:
      endpoint: The fixed provider URL.
      key_env: Environment variable holding the provider key, or empty for no key.

    Returns:
      app: The private embeddings relay.

    """
    _validate_url(endpoint)

    async def relay(request: Request) -> Response:
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 8 * 1024 * 1024:
                return Response(status_code=413)
            body.extend(chunk)
        try:
            headers = _auth_headers(key_env)
        except EmbeddingUnavailableError:
            return Response(status_code=401)
        try:
            async with httpx2.AsyncClient(
                timeout=120.0,
                trust_env=False,
            ) as client:
                response = await client.post(
                    endpoint,
                    content=bytes(body),
                    headers={"Content-Type": "application/json", **headers},
                )
        except (httpx2.HTTPError, httpx2.InvalidURL):
            return Response(status_code=502)
        if response.status_code != 200:
            retry_after = response.headers.get("Retry-After")
            return Response(
                status_code=response.status_code,
                headers={"Retry-After": retry_after}
                if retry_after is not None
                else None,
            )
        return Response(response.content, media_type="application/json")

    return Starlette(routes=[Route("/embeddings", relay, methods=["POST"])])


def create_app() -> Starlette:
    """Build the gateway from its runtime environment.

    Returns:
      app: The application served by Uvicorn.

    """
    _, endpoint = provider_endpoint()
    key_env = os.environ.get(
        "TRACKINIZER_EMBEDDING_KEY_ENV",
        "TRACKINIZER_EMBEDDING_API_KEY",
    )
    return make_gateway(endpoint, key_env=key_env)
