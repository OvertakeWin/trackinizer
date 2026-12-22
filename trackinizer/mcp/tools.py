"""Build the Trackinizer tools shared by stdio and Streamable HTTP."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from trackinizer.client.client import Client
from trackinizer.mcp.catalog import register_graph
from trackinizer.mcp.common import (
    ClientProvider,
    PageSize,
    Text,
    resolve_issue,
    tool_errors,
)
from trackinizer.mcp.groups import ToolGroup, register_groups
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
    from mcp.server import MCPServer  # noqa: PLC0415 -- The MCP SDK is optional.
    from mcp.types import ToolAnnotations  # noqa: PLC0415 -- The MCP SDK is optional.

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
        read_only_hint=False,
        destructive_hint=False,
        open_world_hint=False,
    )
    update = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        open_world_hint=False,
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
        """List one inquiry kind with pagination and typed filters such as owner, labels, or priority.

        Args:
          kind: Record type.
          status: Restrict to one status.
          limit: Maximum records per page.
          offset: Records to skip.
          filters: Additional field constraints.

        Returns:
          items: Matching records and the next offset, if any.

        """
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

        Args:
          query: Search text.
          kind: Limit results to this record type.
          mode: Retrieval strategy.
          limit: Maximum hits.

        Returns:
          results: Record snippets and search availability.

        """
        return dict(
            get_client().search_inquiries(query, kind=kind, mode=mode, limit=limit),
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

        Args:
          query: Text to find in session records.
          mode: Retrieval strategy.
          limit: Maximum hits.

        Returns:
          results: Matching session snippets and positions.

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

        Args:
          owner: Account taking the work.
          reason: Optional claim note.
          idempotency_key: Stable identifier for retries.

        Returns:
          issue: Claimed issue, or null if none is available.

        """
        return {
            "issue": get_client().claim_next_issue(
                owner=owner,
                reason=reason,
                idempotency_key=idempotency_key,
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
        """Change an Issue's status only if it still matches expected_status.

        Args:
          issue: Issue reference.
          expected_status: Required current status.
          status: New status.
          reason: Optional transition note.

        Returns:
          result: Updated issue ID and status.

        """
        uid = resolve_issue(get_client(), issue)
        get_client().transition_status(
            uid,
            expected_from=expected_status,
            to=status,
            actor="",
            reason=reason,
        )
        return {"id": str(uid), "status": status}

    @tool_errors
    def release_issue(issue: str, expected_owner: Text) -> dict[str, object]:
        """Release an Issue's claim only if it is still held by expected_owner.

        Args:
          issue: Issue reference.
          expected_owner: Account that must hold the claim.

        Returns:
          result: Issue ID and cleared owner.

        """
        uid = resolve_issue(get_client(), issue)
        get_client().transition_owner(
            uid,
            expected_from=expected_owner,
            to=None,
            actor="",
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
        """Register work. Validation describes completion criteria. Priority 0 is highest.

        Args:
          title: Work summary.
          description: Scope of work.
          labels: Tags for the issue.
          validation: Acceptance criteria.
          priority: Queue rank, or unset for triage.
          idempotency_key: Stable identifier for retries.

        Returns:
          issue: Created record kind and ID.

        """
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
        """Record a proposition. Use judgement and confidence to state your assessment.

        Args:
          title: Proposition.
          description: Supporting reasoning.
          labels: Tags for the belief.
          judgement: Assessment of the proposition.
          confidence: Stated confidence from zero to one.
          idempotency_key: Stable identifier for retries.

        Returns:
          belief: Created record kind and ID.

        """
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
        """Record a completed experiment's observed result and optional CodeChange IDs.

        Args:
          title: Experiment summary.
          outcome: Observed result.
          description: Method and conditions.
          labels: Tags for the experiment.
          codechanges: Related commit records.
          idempotency_key: Stable identifier for retries.

        Returns:
          experiment: Created record kind and ID.

        """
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
        """Record an existing commit using its full SHA. Include the repository in the description.

        Args:
          title: Change summary.
          sha: Full commit hash.
          description: Repository and details.
          labels: Tags for the change.
          idempotency_key: Stable identifier for retries.

        Returns:
          change: Created record kind and ID.

        """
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

        Args:
          evidence: Supporting or contradicting record.
          claim: Target belief or experiment.
          valence: Signed weight of the evidence.
          relation: Evidential relationship.
          note: Why the evidence applies.

        Returns:
          link: Whether the link was created or changed.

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

        Args:
          issue: Source issue reference.
          output: Record produced by the issue.

        Returns:
          link: Whether the link was created or changed.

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

        Args:
          issue: Source issue reference.
          result: Record to create and link.
          idempotency_key: Stable identifier for retries.

        Returns:
          output: Created record kind and ID.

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
                {"from_index": 0, "to_id": str(issue_id), "edge_kind": "produced_by"},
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
        kind,
        {key: value for key, value in body.items() if value is not None},
    )
    return {"kind": kind, "id": str(uid)}
