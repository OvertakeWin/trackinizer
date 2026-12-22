"""Packaged opt-in deployment factory for remote semantic search."""

from __future__ import annotations

from typing import Literal

import os

from trackinizer.addons.deployment import Deployment, DeploymentError
from trackinizer.addons.embedding.addon import EmbeddingAddon
from trackinizer.addons.embedding.remote import VOYAGE_ENDPOINT, RemoteEmbedder


__all__ = ["remote_embeddings"]


class RemoteEmbeddingDeployment(Deployment.Config, require_defaults=False):
    """The base site with the embedding add-on enabled."""

    embedding: EmbeddingAddon.Config


def provider_endpoint() -> tuple[Literal["voyage", "openai"], str]:
    """Resolve the provider and its endpoint in both the server and gateway.

    Returns:
      provider_endpoint: Provider protocol and full embeddings URL.

    """
    provider = os.environ.get("TRACKINIZER_EMBEDDING_PROVIDER", "voyage")
    if provider not in ("voyage", "openai"):
        raise DeploymentError(
            "TRACKINIZER_EMBEDDING_PROVIDER must be voyage or openai.",
        )
    default = (
        VOYAGE_ENDPOINT
        if provider == "voyage"
        else "https://api.openai.com/v1/embeddings"
    )
    return provider, os.environ.get("TRACKINIZER_EMBEDDING_ENDPOINT") or default


def remote_embeddings() -> Deployment.Config:
    """Index selected inquiry fields through a remote API or a private gateway.

    Returns:
      config: Site configuration with remote embeddings and private defaults.

    """
    provider, endpoint = provider_endpoint()
    model = os.environ.get("TRACKINIZER_EMBEDDING_MODEL") or (
        "voyage-4" if provider == "voyage" else ""
    )
    revision = os.environ.get("TRACKINIZER_EMBEDDING_REVISION") or (
        "voyage-4" if endpoint == VOYAGE_ENDPOINT and model == "voyage-4" else ""
    )
    if not model or not revision:
        raise DeploymentError(
            "Set TRACKINIZER_EMBEDDING_MODEL and TRACKINIZER_EMBEDDING_REVISION "
            "for a custom embedding endpoint or model.",
        )
    try:
        dim = int(os.environ.get("TRACKINIZER_EMBEDDING_DIM") or "1024")
    except ValueError:
        raise DeploymentError("TRACKINIZER_EMBEDDING_DIM must be an integer.") from None
    return RemoteEmbeddingDeployment(
        embedding=EmbeddingAddon.Config(
            model=RemoteEmbedder.Config(
                provider=provider,
                endpoint=endpoint,
                gateway_url=os.environ.get("TRACKINIZER_EMBEDDING_GATEWAY_URL", ""),
                document_model=model,
                document_revision=revision,
                dim=dim,
                send_dimensions=os.environ.get("TRACKINIZER_EMBEDDING_SEND_DIMENSIONS")
                == "1",
            ),
            session_kinds=(),
            edge_notes=False,
            inquiry_fields={
                "Issue": ("title", "description"),
                "Belief": ("title", "description"),
                "Paper": ("title", "paper_abstract"),
            },
        ),
    )
