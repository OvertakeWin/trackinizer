"""Exercise both protocols without network access, credentials or model weights."""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, Final, cast
from unittest.mock import patch

import asyncio

from treekle import json_loads

import httpx2
import pytest

from trackinizer.addons.deployment import deployment_config
from trackinizer.addons.embedding.gateway import make_gateway
from trackinizer.addons.embedding.model import EmbeddingUnavailableError
from trackinizer.addons.embedding.remote import VOYAGE_ENDPOINT, RemoteEmbedder


if TYPE_CHECKING:
    from trackinizer.addons.embedding.remote_deployment import RemoteEmbeddingDeployment


_FACTORY: Final = "trackinizer.addons.embedding.remote_deployment.remote_embeddings"
_OPENAI_ENDPOINT: Final = "https://vectors.example.test/v1/embeddings"


@pytest.mark.asyncio
async def test_voyage_roles_order_and_batch_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEST_EMBEDDING_KEY", "example-key")
    requests: list[dict[str, object]] = []

    def provider(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST"
        assert str(request.url) == VOYAGE_ENDPOINT
        assert request.headers["Authorization"] == "Bearer example-key"
        body = json_loads(request.content.decode(), dict[str, object])
        requests.append(body)
        inputs = cast("list[str]", body["input"])
        vectors = [[3, 4], [0, -9]]
        return httpx2.Response(
            200,
            json={
                "data": [
                    {"index": idx, "embedding": vectors[idx]}
                    for idx in reversed(range(len(inputs)))
                ],
            },
        )

    model = RemoteEmbedder.Config(
        key_env="TEST_EMBEDDING_KEY",
        batch_size=2,
        dim=2,
        document_prefix="doc: ",
        query_prefix="query: ",
    ).make()
    with patch.object(
        httpx2,
        "AsyncClient",
        side_effect=partial(
            httpx2.AsyncClient,
            transport=httpx2.MockTransport(provider),
        ),
    ):
        assert await model.embed_batch([]) == []
        assert await model.embed_batch(["one", "two", "three"]) == [
            [0.6, 0.8],
            [0, -1],
            [0.6, 0.8],
        ]
        assert await model.embed_query("question") == [0.6, 0.8]
    common = {"model": "voyage-4", "output_dimension": 2}
    assert requests == [
        {**common, "input_type": "document", "input": ["doc: one", "doc: two"]},
        {**common, "input_type": "document", "input": ["doc: three"]},
        {**common, "input_type": "query", "input": ["query: question"]},
    ]


@pytest.mark.parametrize("send_dimensions", [False, True])
@pytest.mark.asyncio
async def test_openai_compatible_request(*, send_dimensions: bool) -> None:
    def provider(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == _OPENAI_ENDPOINT
        assert "authorization" not in request.headers
        expected: dict[str, object] = {"input": ["question"], "model": "custom-query"}
        if send_dimensions:
            expected["dimensions"] = 2
        assert json_loads(request.content.decode(), dict[str, object]) == expected
        return httpx2.Response(200, json={"data": [{"index": 0, "embedding": [0, 2]}]})

    model = RemoteEmbedder.Config(
        provider="openai",
        endpoint=_OPENAI_ENDPOINT,
        document_model="custom-doc",
        document_revision="weights-1",
        query_model="custom-query",
        query_revision="weights-2",
        compatible_space="custom-space",
        send_dimensions=send_dimensions,
        dim=2,
    ).make()
    with patch.object(
        httpx2,
        "AsyncClient",
        side_effect=partial(
            httpx2.AsyncClient,
            transport=httpx2.MockTransport(provider),
        ),
    ):
        assert await model.embed_query("question") == [0, 1]


@pytest.mark.parametrize(
    ("content", "count"),
    [
        ("not json", 1),
        ('{"data":[]}', 1),
        ('{"data":[{"index":1,"embedding":[1,2]}]}', 1),
        ('{"data":[{"index":true,"embedding":[1,2]}]}', 1),
        ('{"data":[{"index":0,"embedding":[1,2]},{"index":0,"embedding":[1,2]}]}', 2),
        ('{"data":[{"index":0,"embedding":[1]}]}', 1),
        ('{"data":[{"index":0,"embedding":[0,0]}]}', 1),
        ('{"data":[{"index":0,"embedding":[1e309,1]}]}', 1),
        ('{"data":[{"index":0,"embedding":[true,1]}]}', 1),
        ('{"data":[{"index":0,"embedding":["1",2]}]}', 1),
    ],
)
@pytest.mark.asyncio
async def test_malformed_responses_are_not_retried(content: str, count: int) -> None:
    requests = 0

    def provider(request: httpx2.Request) -> httpx2.Response:
        nonlocal requests
        requests += 1
        body = json_loads(request.content.decode(), dict[str, object])
        assert len(cast("list[str]", body["input"])) == count
        return httpx2.Response(200, content=content)

    model = RemoteEmbedder.Config(dim=2, retries=4, retry_delay_sec=0).make()
    texts = ["example"] * count
    with (
        patch.object(
            httpx2,
            "AsyncClient",
            side_effect=partial(
                httpx2.AsyncClient,
                transport=httpx2.MockTransport(provider),
            ),
        ),
        pytest.raises(EmbeddingUnavailableError, match="Invalid embedding response"),
    ):
        _ = await model.embed_batch(texts)
    assert requests == 1


@pytest.mark.asyncio
async def test_retries_rate_limits_and_timeouts_but_not_auth_errors() -> None:
    statuses = iter([429, 0, 200, 401])
    attempts: list[int] = []

    def provider(_: httpx2.Request) -> httpx2.Response:
        status = next(statuses)
        attempts.append(status)
        if status == 0:
            raise httpx2.ReadTimeout("private input")
        if status != 200:
            return httpx2.Response(status, content="private input")
        return httpx2.Response(
            200,
            json={"data": [{"index": 0, "embedding": [1e308, 1e308]}]},
        )

    model = RemoteEmbedder.Config(dim=2, retries=2, retry_delay_sec=0).make()
    with patch.object(
        httpx2,
        "AsyncClient",
        side_effect=partial(
            httpx2.AsyncClient,
            transport=httpx2.MockTransport(provider),
        ),
    ):
        assert await model.embed_query("q") == pytest.approx([0.70710678, 0.70710678])
        with pytest.raises(EmbeddingUnavailableError, match="HTTP 401"):
            _ = await model.embed_query("private input")
    assert attempts == [429, 0, 200, 401]


@pytest.mark.asyncio
async def test_total_timeout_is_bounded_and_error_omits_private_text() -> None:
    called = 0

    async def provider(_: httpx2.Request) -> httpx2.Response:
        nonlocal called
        called += 1
        await asyncio.Event().wait()
        raise AssertionError

    model = RemoteEmbedder.Config(timeout_sec=0.01, retries=1, retry_delay_sec=0).make()
    with (
        patch.object(
            httpx2,
            "AsyncClient",
            side_effect=partial(
                httpx2.AsyncClient,
                transport=httpx2.MockTransport(provider),
            ),
        ),
        pytest.raises(EmbeddingUnavailableError, match="provider unavailable"),
    ):
        _ = await asyncio.wait_for(model.embed_query("private input"), timeout=1)
    assert called == 2


@pytest.mark.parametrize("key", ["", "\x01example-key", " leading-space"])
@pytest.mark.asyncio
async def test_bad_keys_are_rejected_before_network(
    monkeypatch: pytest.MonkeyPatch,
    key: str,
) -> None:
    monkeypatch.setenv("TEST_EMBEDDING_KEY", key)
    model = RemoteEmbedder.Config(key_env="TEST_EMBEDDING_KEY").make()
    with (
        patch.object(httpx2, "AsyncClient") as client,
        pytest.raises(EmbeddingUnavailableError, match="key is missing or malformed"),
    ):
        _ = await model.embed_query("q")
    client.assert_not_called()


def test_split_models_require_explicit_vector_space() -> None:
    with pytest.raises(ValueError, match="compatible space"):
        _ = RemoteEmbedder.Config(
            query_model="voyage-4-large",
            query_revision="4",
        ).make()


@pytest.mark.parametrize(
    "override",
    [
        "model.document_revision=custom",
        "model.document_prefix=passage:",
        "model.query_prefix=query:",
        "model.dim=512",
        "inquiry_fields={}",
        "edge_notes=true",
        'session_kinds=["UserMessage"]',
    ],
)
def test_packaged_factory_uses_existing_settings_identity(override: str) -> None:
    base = cast("RemoteEmbeddingDeployment", deployment_config(_FACTORY, overrides=[]))
    changed = cast(
        "RemoteEmbeddingDeployment",
        deployment_config(_FACTORY, overrides=[f"embedding.{override}"]),
    )
    assert changed.embedding.make().settings.key != base.embedding.make().settings.key


def test_model_identity_includes_both_models_but_not_transport_settings() -> None:
    config = RemoteEmbedder.Config(
        query_model="voyage-4-large",
        query_revision="4",
        compatible_space="voyage-4",
    )
    assert replace(config, query_revision="5").make().name != config.make().name
    assert (
        replace(config, query_model="voyage-4-lite").make().name != config.make().name
    )
    assert replace(config, endpoint=_OPENAI_ENDPOINT).make().name != config.make().name
    assert (
        replace(config, batch_size=2, gateway_url="http://gateway.test/embeddings")
        .make()
        .name
        == config.make().name
    )


@pytest.mark.asyncio
async def test_gateway_owns_key_targets_fixed_endpoint_and_drops_error_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEST_EMBEDDING_KEY", "gateway-key")
    body = b'{"input":["private text"],"model":"voyage-4"}'
    requests: list[httpx2.Request] = []

    def provider(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        assert str(request.url) == VOYAGE_ENDPOINT
        assert request.content == body
        assert request.headers["Authorization"] == "Bearer gateway-key"
        assert "X-Forwarded-Host" not in request.headers
        return httpx2.Response(
            429,
            content="private text",
            headers={"Retry-After": "1"},
        )

    gateway = make_gateway(VOYAGE_ENDPOINT, key_env="TEST_EMBEDDING_KEY")
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=gateway),
        base_url="http://gateway.test",
    ) as client:
        with patch.object(
            httpx2,
            "AsyncClient",
            side_effect=partial(
                httpx2.AsyncClient,
                transport=httpx2.MockTransport(provider),
            ),
        ):
            response = await client.post(
                "/embeddings?url=https://other.test",
                content=body,
                headers={
                    "Authorization": "Bearer caller",
                    "X-Forwarded-Host": "other.test",
                },
            )
            assert response.status_code == 429
            assert response.headers["Retry-After"] == "1"
            assert response.content == b""
            assert (await client.get("/embeddings")).status_code == 405
            assert (await client.post("/other", content=body)).status_code == 404
    assert len(requests) == 1


if __name__ == "__main__":
    from trackinizer.lib.testing.runner import test_main

    test_main(__file__)
