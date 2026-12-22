"""Async Voyage and OpenAI-compatible embedding models."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Final, Literal, cast
from urllib.parse import urlsplit

import asyncio
import hashlib
import math
import os

from configgle import Fig

import httpx2

from trackinizer.addons.embedding.model import EmbeddingUnavailableError


if TYPE_CHECKING:
    from collections.abc import Sequence


__all__ = ["VOYAGE_ENDPOINT", "RemoteEmbedder"]

VOYAGE_ENDPOINT: Final = "https://api.voyageai.com/v1/embeddings"
_TRANSIENT_STATUS: Final = frozenset({408, 429, 500, 502, 503, 504})
_TRANSIENT_IO = (
    httpx2.TimeoutException,
    httpx2.NetworkError,
    httpx2.RemoteProtocolError,
    TimeoutError,
)


class RemoteEmbedder:
    """Send only embedding inputs to a fixed endpoint and return unit vectors."""

    class Config(Fig["RemoteEmbedder"]):
        provider: Literal["voyage", "openai"] = "voyage"
        endpoint: str = (
            VOYAGE_ENDPOINT  # house-ignore[globals] -- Shared with the gateway.
        )
        """Full provider embeddings URL, also part of the vector identity."""

        gateway_url: str = ""
        """Optional private relay serving the same protocol."""

        document_model: str = "voyage-4"
        document_revision: str = "voyage-4"
        """Operator-supplied identity of the deployed weights or API revision."""

        query_model: str = ""
        query_revision: str = ""
        compatible_space: str = ""
        """Required with a separate query identity; names a verified common space."""

        dim: int = 1_024
        send_dimensions: bool = False
        """Send OpenAI's optional dimensions field. Voyage always sends its width."""

        document_prefix: str = ""
        query_prefix: str = ""
        key_env: str = ""
        """Optional bearer key environment variable for standalone use."""

        batch_size: int = 32
        timeout_sec: float = 5.0
        retries: int = 1
        retry_delay_sec: float = 0.25

    def __init__(self, config: Config) -> None:
        if config.provider not in ("voyage", "openai"):
            raise ValueError("Embedding provider must be voyage or openai.")
        _validate_url(config.endpoint)
        if config.gateway_url:
            _validate_url(config.gateway_url)
            if config.key_env:
                raise ValueError("Configure provider credentials on the gateway.")
        if not config.document_model.strip() or not config.document_revision.strip():
            raise ValueError("Embeddings require a document model and revision.")
        if (config.query_model or config.query_revision) and not all(
            value.strip()
            for value in (
                config.query_model,
                config.query_revision,
                config.compatible_space,
            )
        ):
            raise ValueError(
                "Separate query models require a model, revision and compatible space.",
            )
        if (
            config.dim < 1
            or config.dim > 4_000
            or config.batch_size < 1
            or config.batch_size > 1_000
        ):
            raise ValueError("Embedding dimensions or batch size is out of range.")
        if (
            not math.isfinite(config.timeout_sec)
            or config.timeout_sec <= 0
            or config.timeout_sec > 120
            or config.retries < 0
            or config.retries > 4
        ):
            raise ValueError("Embedding timeout or retry count is out of range.")
        if (
            not math.isfinite(config.retry_delay_sec)
            or config.retry_delay_sec < 0
            or config.retry_delay_sec > 5
        ):
            raise ValueError("Embedding retry delay is out of range.")

        self._config = replace(config)
        self._url = config.gateway_url or config.endpoint
        self._query_model = config.query_model or config.document_model
        self.dim = config.dim
        identity = (
            "remote-v1",
            config.provider,
            config.endpoint,
            config.dim,
            config.document_model,
            config.document_revision,
            config.document_prefix,
            self._query_model,
            config.query_revision or config.document_revision,
            config.query_prefix,
            config.compatible_space,
            config.provider == "voyage" or config.send_dimensions,
        )
        self._name = "remote:" + hashlib.sha256(repr(identity).encode()).hexdigest()

    @property
    def name(self) -> str:
        """Identity of both model roles and their preprocessing."""
        return self._name

    async def embed_batch(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed document batches in input order."""
        return await self._embed(texts, role="document")

    async def embed_query(self, text: str) -> list[float]:
        """Embed one query in the configured document vector space."""
        [vector] = await self._embed([text], role="query")
        return vector

    async def _embed(
        self,
        texts: Sequence[str],
        *,
        role: Literal["document", "query"],
    ) -> list[list[float]]:
        if not texts:
            return []
        config = self._config
        prefix = config.query_prefix if role == "query" else config.document_prefix
        model = self._query_model if role == "query" else config.document_model
        vectors: list[list[float]] = []
        async with httpx2.AsyncClient(
            headers=_auth_headers(config.key_env),
            timeout=config.timeout_sec,
            trust_env=False,
        ) as client:
            for start in range(0, len(texts), config.batch_size):
                batch = [
                    prefix + text for text in texts[start : start + config.batch_size]
                ]
                body: dict[str, object] = {"input": batch, "model": model}
                if config.provider == "voyage":
                    body.update(input_type=role, output_dimension=self.dim)
                elif config.send_dimensions:
                    body["dimensions"] = self.dim
                response = await self._post(client, body)
                vectors.extend(_vectors(response, count=len(batch), dim=self.dim))
        return vectors

    async def _post(
        self,
        client: httpx2.AsyncClient,
        body: dict[str, object],
    ) -> httpx2.Response:
        config = self._config
        for attempt in range(config.retries + 1):
            delay = min(5.0, config.retry_delay_sec * (1 << attempt))
            try:
                async with asyncio.timeout(config.timeout_sec):
                    response = await client.post(self._url, json=body)
            except _TRANSIENT_IO:
                if attempt == config.retries:
                    raise EmbeddingUnavailableError(
                        "Embedding provider unavailable.",
                    ) from None
            except (httpx2.HTTPError, httpx2.InvalidURL):
                raise EmbeddingUnavailableError("Embedding request failed.") from None
            else:
                status = response.status_code
                if status == 200:
                    return response
                if status not in _TRANSIENT_STATUS or attempt == config.retries:
                    raise EmbeddingUnavailableError(
                        f"Embedding provider returned HTTP {status}.",
                    )
                retry_after = response.headers.get("Retry-After", "")
                if (
                    retry_after.isascii()
                    and retry_after.isdecimal()
                    and len(retry_after) < 5
                ):
                    delay = min(5.0, max(delay, float(retry_after)))
            if delay:
                await asyncio.sleep(delay)  # house-ignore[sleep] -- HTTP retry backoff.
        raise AssertionError("Embedding retry loop exhausted.")


def _validate_url(url: str) -> None:
    parts = urlsplit(url)
    if (
        parts.scheme not in ("http", "https")
        or parts.hostname is None
        or parts.username is not None
        or parts.query
        or parts.fragment
        or any(char.isspace() or ord(char) < 32 for char in url)
    ):
        raise ValueError(
            "Use an HTTP(S) embeddings URL without credentials or query parameters.",
        )


def _auth_headers(key_env: str) -> dict[str, str]:
    if not key_env:
        return {}
    key = os.environ.get(key_env, "")
    if not key or any(ord(char) < 33 or ord(char) > 126 for char in key):
        raise EmbeddingUnavailableError("Embedding API key is missing or malformed.")
    return {"Authorization": f"Bearer {key}"}


def _vectors(response: httpx2.Response, *, count: int, dim: int) -> list[list[float]]:
    try:
        return _parse_vectors(response.json(), count=count, dim=dim)
    except (OverflowError, TypeError, ValueError):
        raise EmbeddingUnavailableError("Invalid embedding response.") from None


def _parse_vectors(payload: object, *, count: int, dim: int) -> list[list[float]]:
    if not isinstance(payload, dict):
        raise TypeError
    data = cast("dict[str, object]", payload).get("data")
    if not isinstance(data, list):
        raise TypeError
    rows = cast("list[object]", data)
    if len(rows) != count:
        raise ValueError
    vectors: dict[int, list[float]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise TypeError
        entry = cast("dict[str, object]", row)
        index, vector = entry.get("index"), entry.get("embedding")
        if type(index) is not int or index < 0 or index >= count or index in vectors:
            raise ValueError
        vectors[index] = _normalize(vector, dim=dim)
    return [vectors[index] for index in range(count)]


def _normalize(vector: object, *, dim: int) -> list[float]:
    if not isinstance(vector, list):
        raise TypeError
    entries = cast("list[object]", vector)
    if len(entries) != dim:
        raise ValueError
    values: list[float] = []
    for value in entries:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise TypeError
        if not math.isfinite(value):
            raise ValueError
        values.append(float(value))
    scale = max(map(abs, values))
    if scale == 0:
        raise ValueError
    scaled = [value / scale for value in values]
    norm = math.hypot(*scaled)
    return [value / norm for value in scaled]
