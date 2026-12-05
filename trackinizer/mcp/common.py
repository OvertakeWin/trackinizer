"""Shared tool boundaries for the Trackinizer MCP server."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

import functools

from pydantic import Field

from trackinizer.client.errors import ClientError, server_answer
from trackinizer.trax.grammar import parse_ref


if TYPE_CHECKING:
    from collections.abc import Callable
    from uuid import UUID

    from trackinizer.client.client import Client
    from trackinizer.types.inquiries import Inquiry


type ClientProvider = Callable[[], Client]
type PageSize = Annotated[int, Field(ge=1, le=50)]
type Text = Annotated[str, Field(min_length=1)]
type Offset = Annotated[int, Field(ge=0)]


def tool_errors[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Return a tool that surfaces actionable client errors."""
    from mcp.server.mcpserver.exceptions import ToolError  # noqa: PLC0415 -- optional SDK

    @functools.wraps(fn)
    def call(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return fn(*args, **kwargs)
        except ClientError as exc:
            raise ToolError(f"Trackinizer: {server_answer(exc)}") from exc
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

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
