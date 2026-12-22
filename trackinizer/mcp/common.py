"""Shared tool boundaries for the Trackinizer MCP server."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated
from uuid import UUID

import functools
import re

from pydantic import Field

from trackinizer.client.errors import ClientError, server_answer
from trackinizer.trax.grammar import parse_ref


if TYPE_CHECKING:
    from collections.abc import Callable

    from trackinizer.client.client import Client
    from trackinizer.types.inquiries import Inquiry


type ClientProvider = Callable[[], Client]
type PageSize = Annotated[int, Field(ge=1, le=50)]
type Text = Annotated[str, Field(min_length=1)]
type Offset = Annotated[int, Field(ge=0)]


def key_can_write(client: Client, *, require_key: bool) -> bool:
    """Read the effective role for the credential Trackinizer authenticated.

    Args:
      client: Trackinizer client configured for the current caller.
      require_key: Require a real API key even if the upstream runs without auth.

    Returns:
      writable: Whether Trackinizer reports a writer or admin role.

    Raises:
      ClientError: Authentication failed or the profile lacks a supported role.

    """
    profile = client.get("/api/me/profile")
    if not isinstance(profile, dict):
        raise ClientError("Unexpected Trackinizer profile.")
    key_id = profile.get("api_key_id")
    if require_key:
        try:
            valid = isinstance(key_id, str) and UUID(key_id).int != 0
        except ValueError:
            valid = False
        if not valid:
            # The no-auth profile answers 200 with no authenticated key ID.
            raise ClientError(
                "A valid Trackinizer API token is required.",
                status_code=401,
            )
    role = profile.get("role")
    if role not in ("viewer", "writer", "admin"):
        raise ClientError("Unexpected Trackinizer role in profile.")
    return role in ("writer", "admin")


def tool_errors[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Return a tool that surfaces actionable client errors.

    Args:
      fn: Tool implementation.

    Returns:
      tool: The wrapped callable with its public MCP description.

    """

    @functools.wraps(fn)
    def call(*args: P.args, **kwargs: P.kwargs) -> R:
        from mcp.server.mcpserver.exceptions import ToolError  # noqa: PLC0415 -- The base wheel has no MCP SDK.

        try:
            return fn(*args, **kwargs)
        except ClientError as exc:
            raise ToolError(f"Trackinizer: {server_answer(exc)}") from exc
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

    # The SDK already publishes the parameter and return schemas separately.
    if call.__doc__ is not None:
        summary = re.split(r"\n\s*(?:Args|Returns):\n", call.__doc__, maxsplit=1)[0]
        call.__doc__ = summary + "\n" if "\n" in summary else summary
    return call


def resolve_kind(client: Client, ref: str, expected: Inquiry.InquiryKind) -> UUID:
    """Resolve an inquiry reference and enforce its expected kind."""
    kind, uid = client.resolve_id(parse_ref(ref))
    if kind != expected:
        raise ValueError(f"reference must name a {expected}")
    return uid


def resolve_issue(client: Client, ref: str) -> UUID:
    """Resolve an Issue by UUID or Kind#number."""
    return resolve_kind(client, ref, "Issue")
