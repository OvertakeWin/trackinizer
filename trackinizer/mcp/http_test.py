"""Streamable HTTP validates and isolates Trackinizer bearer credentials."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from starlette.testclient import TestClient

import httpx2
import pytest

from trackinizer.client.client import Client
from trackinizer.mcp import http


_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-11-25",
}


def _tool(name: str, arguments: dict[str, object]) -> dict[str, object]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }


def test_http_auth_uses_only_the_current_requests_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid = str(uuid4())
    profile_key = str(uuid4())

    def backend(request: httpx2.Request) -> httpx2.Response:
        presented = request.headers["Authorization"].removeprefix("Bearer ")
        if request.url.path == "/api/me/profile":
            if presented == "upstream-unavailable":
                return httpx2.Response(429, json={"detail": "busy"})
            if presented == "no-auth-mode":
                return httpx2.Response(200, json={"role": "admin", "api_key_id": None})
            if presented not in {"viewer-key", "writer-key"}:
                return httpx2.Response(401, json={"detail": "invalid token"})
            return httpx2.Response(200, json={"api_key_id": profile_key})
        if request.url.path == "/api/inquiries/next_issue":
            return httpx2.Response(200, json={"title": presented})
        assert request.url.path == "/api/inquiries/issue"
        if presented != "writer-key":
            return httpx2.Response(403, json={"detail": "writer role required"})
        return httpx2.Response(201, json={"id": uid})

    def new_client(base_url: str, *, api_key: str) -> Client:
        return Client(
            base_url, api_key=api_key, transport=httpx2.MockTransport(backend)
        )

    monkeypatch.setattr(http, "Client", new_client)
    app = http.make_http_app("https://upstream.example.com", allow_writes=True)
    with TestClient(app, base_url="http://localhost:8766", headers=_HEADERS) as client:
        body = _tool("next_issue", {})
        unauthorized = client.post("/mcp", json=body)
        assert unauthorized.status_code == 401
        assert unauthorized.headers["WWW-Authenticate"] == "Bearer"
        assert (
            client.post(
                "/mcp", json=body, headers={"Authorization": "Bearer no-auth-mode"}
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/mcp", json=body, headers={"Authorization": "Bearer revoked"}
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/mcp",
                json=body,
                headers={"Authorization": "Bearer upstream-unavailable"},
            ).status_code
            == 503
        )
        auth = {"Authorization": "Bearer writer-key"}
        assert (
            client.post(
                "/mcp", json=body, headers={**auth, "Origin": "https://example.com"}
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/mcp", json=body, headers={**auth, "Host": "example.com"}
            ).status_code
            == 421
        )

        def post(token: str, request: dict[str, object]) -> httpx2.Response:
            return client.post(
                "/mcp", json=request, headers={"Authorization": f"Bearer {token}"}
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            viewer = executor.submit(post, "viewer-key", body)
            writer = executor.submit(post, "writer-key", body)
            assert (
                viewer.result().json()["result"]["structuredContent"]["issue"]["title"]
                == "viewer-key"
            )
            assert (
                writer.result().json()["result"]["structuredContent"]["issue"]["title"]
                == "writer-key"
            )
        write = _tool("create_issue", {"title": "Track this"})
        denied = post("viewer-key", write)
        assert denied.json()["result"]["isError"] is True
        accepted = post("writer-key", write)
        assert accepted.json()["result"]["structuredContent"]["id"] == uid
        assert accepted.status_code == 200
