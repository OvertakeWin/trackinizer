"""Serve Trackinizer tools over stdio or authenticated Streamable HTTP."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID

import argparse
import os
import sys

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from trackinizer.client.client import Client
from trackinizer.client.errors import ClientError
from trackinizer.mcp.catalog import register_graph
from trackinizer.mcp.common import (
    ClientProvider,
    PageSize,
    Text,
    key_can_write,
    resolve_issue,
    tool_errors,
)
from trackinizer.mcp.groups import ToolGroup, register_groups
from trackinizer.trax.client_cache import close_clients
from trackinizer.trax.connection import connect
from trackinizer.trax.grammar import parse_ref
from trackinizer.types.inquiries import Belief, Inquiry
from trackinizer.wire.filters import Filter  # noqa: TC001 -- MCP tool schema.
from trackinizer.wire.wire_sessions import SearchMode  # noqa: TC001 -- MCP tool schemas.


if TYPE_CHECKING:
    from mcp.server import MCPServer


type CommitSHA = Annotated[
    str,
    StringConstraints(to_lower=True, pattern=r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$"),
]


class _IssueResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Text
    description: str | None = None
    labels: list[str] | None = None


class _BeliefResult(_IssueResult):
    kind: Literal["Belief"]
    judgement: Belief.Judgement | None = None
    confidence: Annotated[float, Field(ge=0, le=1)] | None = None


class _ExperimentResult(_IssueResult):
    kind: Literal["Experiment"]
    outcome: Text
    codechanges: list[UUID] | None = None


class _CodeChangeResult(_IssueResult):
    kind: Literal["CodeChange"]
    sha: CommitSHA


type IssueResult = Annotated[
    _BeliefResult | _ExperimentResult | _CodeChangeResult,
    Field(discriminator="kind"),
]


def _submit(
    client: Client,
    kind: Inquiry.InquiryKind,
    title: str,
    *,
    description: str | None,
    labels: list[str] | None,
    idempotency_key: UUID | None,
    **fields: object,
) -> dict[str, str]:
    body = {
        "title": title,
        "description": description,
        "labels": labels,
        "idempotency_key": str(idempotency_key) if idempotency_key else None,
        **fields,
    }
    uid = client.submit(
        kind, {key: value for key, value in body.items() if value is not None}
    )
    return {"kind": kind, "id": str(uid)}


def make_server(
    client: Client | ClientProvider,
    *,
    allow_writes: bool = False,
    groups: tuple[ToolGroup, ...] = (),
) -> MCPServer[None]:
    """Build the tool surface for one Trackinizer connection.

    Args:
      client: A fixed client or a provider for the current request.
      allow_writes: Advertise the write tools. Trackinizer checks permissions.
      groups: Additional tool groups to advertise.

    Returns:
      server: The shared tool server for stdio or HTTP.

    """
    from mcp.server import MCPServer  # noqa: PLC0415 -- optional SDK
    from mcp.types import ToolAnnotations  # noqa: PLC0415 -- optional SDK

    def get_client() -> Client:
        return client if isinstance(client, Client) else client()

    server = MCPServer[None](
        name="trackinizer",
        instructions=(
            "Search Trackinizer's knowledge graph and past sessions. References "
            "are UUIDs or Kind#number, such as Issue#42. next_issue previews work; "
            "claim_next_issue assigns it. Reuse the same idempotency_key when "
            "retrying the same intended creation or claim."
        ),
    )
    read = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    create = ToolAnnotations(
        read_only_hint=False, destructive_hint=False, open_world_hint=False
    )
    update = ToolAnnotations(
        read_only_hint=False, destructive_hint=True, open_world_hint=False
    )

    @server.tool(annotations=read)
    @tool_errors
    def list_inquiries(
        kind: Inquiry.InquiryKind = "Issue",
        *,
        status: Inquiry.Status | None = None,
        limit: PageSize = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
        filters: Annotated[list[Filter], Field(max_length=20)] | None = None,
    ) -> dict[str, object]:
        """List one inquiry kind with pagination and typed filters such as owner, labels, or priority."""
        items = get_client().list_kind(
            kind,
            status=status,
            limit=limit,
            offset=offset,
            filters=filters or (),
            fields=(
                "id",
                "kind",
                "seq",
                "title",
                "status",
                "labels",
                "owner",
                "priority",
            ),
        )
        return {
            "items": items,
            "next_offset": offset + limit if len(items) == limit else None,
        }

    @server.tool(annotations=read)
    @tool_errors
    def get_inquiry(ref: str) -> dict[str, object]:
        """Read a record, its relationships, and its change history by UUID or Kind#number."""
        kind, uid, detail = get_client().get_inquiry(parse_ref(ref))
        return {"kind": kind, "id": str(uid), "detail": detail}

    @server.tool(annotations=read)
    @tool_errors
    def search_inquiries(
        query: Text,
        *,
        kind: Inquiry.InquiryKind | None = None,
        mode: SearchMode = "fused",
        limit: PageSize = 20,
    ) -> dict[str, object]:
        """Search records and edge notes. Omit kind to search across record types.

        Results include snippets, record IDs and numbers, and search availability
        flags. Fused search combines keywords and embeddings when available.
        """
        return dict(
            get_client().search_inquiries(query, kind=kind, mode=mode, limit=limit)
        )

    @server.tool(annotations=read)
    @tool_errors
    def search_sessions(
        query: Text,
        *,
        mode: SearchMode = "fused",
        limit: PageSize = 20,
    ) -> dict[str, object]:
        """Search recorded agent sessions.

        Each hit includes a snippet, session ID, and record position (part and index).
        """
        return dict(get_client().search_sessions(query, mode=mode, limit=limit))

    @server.tool(annotations=read)
    @tool_errors
    def next_issue() -> dict[str, object]:
        """Return the server's next available issue without assigning or claiming it."""
        return {"issue": get_client().next_issue()}

    @tool_errors
    def claim_next_issue(
        owner: Text,
        *,
        reason: str = "",
        idempotency_key: UUID | None = None,
    ) -> dict[str, object]:
        """Assign the next available issue to the named owner in one operation.

        A null issue means no work is claimable right now. Reuse the same
        idempotency key to retry a claim whose outcome is uncertain.
        """
        return {
            "issue": get_client().claim_next_issue(
                owner=owner, reason=reason, idempotency_key=idempotency_key
            ),
        }

    @tool_errors
    def transition_issue(
        issue: str,
        expected_status: Inquiry.Status,
        status: Literal["active", "complete", "stopped"],
        *,
        reason: str = "",
    ) -> dict[str, str]:
        """Change an Issue's status only if it still matches expected_status."""
        uid = resolve_issue(get_client(), issue)
        get_client().transition_status(
            uid, expected_from=expected_status, to=status, actor="", reason=reason
        )
        return {"id": str(uid), "status": status}

    @tool_errors
    def release_issue(issue: str, expected_owner: Text) -> dict[str, object]:
        """Release an Issue's claim only if it is still held by expected_owner."""
        uid = resolve_issue(get_client(), issue)
        get_client().transition_owner(
            uid, expected_from=expected_owner, to=None, actor=""
        )
        return {"id": str(uid), "owner": None}

    @tool_errors
    def create_issue(
        title: Text,
        *,
        description: str | None = None,
        labels: list[str] | None = None,
        validation: str | None = None,
        priority: Annotated[int, Field(ge=0)] | None = None,
        idempotency_key: UUID | None = None,
    ) -> dict[str, str]:
        """Register work. Validation describes completion criteria. Priority 0 is highest."""
        return _submit(
            get_client(),
            "Issue",
            title,
            description=description,
            labels=labels,
            idempotency_key=idempotency_key,
            validation=validation,
            priority=priority,
        )

    @tool_errors
    def create_belief(
        title: Text,
        *,
        description: str | None = None,
        labels: list[str] | None = None,
        judgement: Belief.Judgement | None = None,
        confidence: Annotated[float, Field(ge=0, le=1)] | None = None,
        idempotency_key: UUID | None = None,
    ) -> dict[str, str]:
        """Record a proposition. Use judgement and confidence to state your assessment."""
        return _submit(
            get_client(),
            "Belief",
            title,
            description=description,
            labels=labels,
            idempotency_key=idempotency_key,
            judgement=judgement,
            confidence=confidence,
        )

    @tool_errors
    def create_experiment(
        title: Text,
        outcome: Text,
        *,
        description: str | None = None,
        labels: list[str] | None = None,
        codechanges: list[UUID] | None = None,
        idempotency_key: UUID | None = None,
    ) -> dict[str, str]:
        """Record a completed experiment's observed result and optional CodeChange IDs."""
        return _submit(
            get_client(),
            "Experiment",
            title,
            description=description,
            labels=labels,
            idempotency_key=idempotency_key,
            outcome=outcome,
            status="complete",
            codechanges=None
            if codechanges is None
            else [str(uid) for uid in codechanges],
        )

    @tool_errors
    def create_codechange(
        title: Text,
        sha: CommitSHA,
        *,
        description: str | None = None,
        labels: list[str] | None = None,
        idempotency_key: UUID | None = None,
    ) -> dict[str, str]:
        """Record an existing commit using its full SHA. Include the repository in the description."""
        return _submit(
            get_client(),
            "CodeChange",
            title,
            description=description,
            labels=labels,
            idempotency_key=idempotency_key,
            sha=sha,
        )

    @tool_errors
    def link_evidence(
        evidence: str,
        claim: str,
        valence: Annotated[float, Field(ge=-1, le=1)],
        *,
        relation: Literal["favors", "proves"] = "favors",
        note: str = "",
    ) -> dict[str, bool]:
        """Link evidence to a Belief or Experiment.

        Positive valence supports the claim and negative valence contradicts it. Use favors for
        context or proves for load-bearing evidence. Repeating a link can update
        its weight and note.
        """
        _, evidence_id = get_client().resolve_id(parse_ref(evidence))
        _, claim_id = get_client().resolve_id(parse_ref(claim))
        result = get_client().add_edge(
            evidence_id,
            claim_id,
            relation,
            actor="",
            valence=valence,
            note=note,
        )
        return {"created": result.created, "changed": result.changed}

    @tool_errors
    def record_issue_output(issue: str, output: str) -> dict[str, bool]:
        """Link an existing output to the Issue that produced it.

        Both references accept a UUID or Kind#number. Use this for provenance, such
        as an Experiment or CodeChange produced by an Issue.
        """
        issue_id = resolve_issue(get_client(), issue)
        _, output_id = get_client().resolve_id(parse_ref(output))
        result = get_client().add_edge(output_id, issue_id, "produced_by", actor="")
        return {"created": result.created, "changed": result.changed}

    @tool_errors
    def file_issue_result(
        issue: str,
        result: IssueResult,
        *,
        idempotency_key: UUID | None = None,
    ) -> dict[str, str]:
        """Create a Belief, completed Experiment, or CodeChange and link it to its Issue.

        Creation and linking share one transaction. This leaves the Issue's
        status and claim alone. Reuse the same idempotency key on a retry.
        """
        issue_id = resolve_issue(get_client(), issue)
        body = result.model_dump(mode="json", exclude_none=True)
        if result.kind == "Experiment":
            body["status"] = "complete"
        if idempotency_key is not None:
            body["idempotency_key"] = str(idempotency_key)
        [uid] = get_client().submit_batch(
            [(result.kind, body)],
            edges=[
                {"from_index": 0, "to_id": str(issue_id), "edge_kind": "produced_by"}
            ],
        )
        return {"kind": result.kind, "id": str(uid)}

    if allow_writes:
        for tool in (
            create_issue,
            create_belief,
            create_experiment,
            create_codechange,
            file_issue_result,
        ):
            server.add_tool(tool, annotations=create)
        for tool in (claim_next_issue, transition_issue, release_issue):
            server.add_tool(tool, annotations=update)
        server.add_tool(
            record_issue_output,
            annotations=ToolAnnotations(
                read_only_hint=False,
                destructive_hint=False,
                idempotent_hint=True,
                open_world_hint=False,
            ),
        )
        server.add_tool(
            link_evidence,
            annotations=ToolAnnotations(
                read_only_hint=False,
                destructive_hint=True,
                idempotent_hint=True,
                open_world_hint=False,
            ),
        )
    register_graph(server, get_client, allow_writes=allow_writes)
    register_groups(server, get_client, groups, allow_writes=allow_writes)
    return server


def main() -> int:
    """Run Trackinizer MCP on the selected transport."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", help="Use a named trax profile.")
    # Existing client configurations can still pass the old flag. It grants no access.
    parser.add_argument("--write", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--group",
        action="append",
        choices=("sessions", "workspaces", "operations"),
        default=[],
        help="Enable an extra tool group. Repeat to enable multiple groups.",
    )
    http = parser.add_argument_group("Streamable HTTP")
    http.add_argument(
        "--transport", choices=("stdio", "streamable-http"), default="stdio"
    )
    http.add_argument(
        "--host", dest="listen_host", default="127.0.0.1", help="Local listen address."
    )
    http.add_argument(
        "--port", dest="listen_port", type=int, default=8766, help="Local listen port."
    )
    http.add_argument(
        "--upstream",
        default=os.environ.get("TRACKINIZER_URL"),
        help="Trackinizer API base URL.",
    )
    http.add_argument(
        "--allowed-host",
        action="append",
        default=[],
        help="Allow an additional proxy Host header. Repeatable.",
    )
    http.add_argument(
        "--allowed-origin",
        action="append",
        default=[],
        help="Allow a browser Origin header. Repeatable.",
    )
    args = parser.parse_args()
    if args.transport == "streamable-http":
        if args.profile is not None:
            parser.error(
                "--profile applies to stdio. Use --upstream for Streamable HTTP."
            )
        if not args.upstream:
            parser.error("Streamable HTTP requires --upstream or TRACKINIZER_URL.")

    try:
        if args.transport == "streamable-http":
            from trackinizer.mcp.http import serve_http  # noqa: PLC0415 -- optional transport

            serve_http(
                args.upstream,
                host=args.listen_host,
                port=args.listen_port,
                allowed_hosts=args.allowed_host,
                allowed_origins=args.allowed_origin,
                groups=tuple(args.group),
            )
            return 0
        client = connect(args)
        make_server(
            client,
            allow_writes=key_can_write(client, require_key=bool(client.api_key)),
            groups=tuple(args.group),
        ).run()
    except ModuleNotFoundError as exc:
        if exc.name != "mcp":
            raise
        sys.stderr.write("Install trackinizer[mcp] to run trackinizer-mcp.\n")
        return 2
    except ClientError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    finally:
        close_clients()
    return 0


if __name__ == "__main__":
    sys.exit(main())
