"""General-purpose graph, work queue, and research MCP tools."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal, cast, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue
from treekle import from_plain

from trackinizer.mcp.common import (
    ClientProvider,
    Offset,
    PageSize,
    Text,
    resolve_issue,
    resolve_kind,
    tool_errors,
)
from trackinizer.trax.grammar import parse_ref
from trackinizer.types.change_log import Change  # noqa: TC001 -- MCP tool schema.
from trackinizer.types.edges import Edge  # noqa: TC001 -- MCP tool schema.
from trackinizer.types.inquiries import KIND_TO_CLASS
from trackinizer.wire.bodies import BatchEdge  # noqa: TC001 -- MCP tool schema.
from trackinizer.wire.filters import FILTER_OPS
from trackinizer.wire.wire_metrics_query import MetricMaskClause  # noqa: TC001 -- MCP tool schema.


if TYPE_CHECKING:
    from mcp.server import MCPServer


type ArtifactKind = Literal["Artifact", "Paper", "WebResult", "WebSearch"]
type RecordKind = Literal[
    "Issue",
    "Artifact",
    "Belief",
    "Experiment",
    "CodeChange",
    "Paper",
    "WebResult",
    "WebSearch",
]
type EditableField = Literal[
    "title",
    "description",
    "labels",
    "issue_kind",
    "validation",
    "priority",
    "outcome",
    "codechanges",
    "config",
    "source",
    "judgement",
    "confidence",
    "sha",
    "url",
    "query",
    "provider",
    "authors",
    "abstract",
    "publication_type",
    "venue",
    "subvenue",
    "publish_date",
]

_CREATE_FIELDS: dict[str, set[str]] = {
    "Issue": {"issue_kind", "validation", "priority", "narrows", "requires"},
    "Artifact": set(),
    "Belief": {"judgement", "confidence", "proved_by", "favored_by"},
    "Experiment": {"outcome", "codechanges", "config"},
    "CodeChange": {"sha"},
    "Paper": {
        "abstract",
        "authors",
        "publication_type",
        "venue",
        "subvenue",
        "publish_date",
        "source",
        "google_scholar_cluster_id",
        "google_scholar_cites_id",
    },
    "WebResult": {"url"},
    "WebSearch": {"query", "provider"},
}


class _NewRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: RecordKind
    title: Text
    description: str | None = None
    labels: list[str] | None = None
    idempotency_key: UUID | None = None
    fields: dict[str, JsonValue] = Field(default_factory=dict)

    def body(self) -> dict[str, object]:
        unknown = self.fields.keys() - _CREATE_FIELDS[self.kind]
        if unknown:
            raise ValueError(
                f"Unsupported {self.kind} fields: {', '.join(sorted(unknown))}",
            )
        return {
            **self.model_dump(mode="json", exclude_none=True, exclude={"fields"}),
            **self.fields,
        }


def register_graph(
    server: MCPServer[None],
    get_client: ClientProvider,
    *,
    allow_writes: bool,
) -> None:
    """Register the shared graph and work tools.

    Args:
      server: MCP server for this connection.
      get_client: Provide the client for the current request.
      allow_writes: Enable tools reserved for writable connections.

    """
    from mcp.types import ToolAnnotations  # noqa: PLC0415 -- The MCP SDK is optional.

    tools = _GraphTools(get_client)
    read = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    for tool in (
        tools.describe_schema,
        tools.get_related_inquiries,
        tools.list_changes,
        tools.get_belief_assessment,
        tools.query_experiment_metrics,
        tools.get_inquiry_cost,
    ):
        server.add_tool(tool, annotations=read)
    if allow_writes:
        create = ToolAnnotations(destructive_hint=False, open_world_hint=False)
        update = ToolAnnotations(destructive_hint=True, open_world_hint=False)
        for tool in (
            tools.create_subissue,
            tools.add_issue_dependency,
            tools.create_artifact,
            tools.create_inquiry_batch,
        ):
            server.add_tool(tool, annotations=create)
        for tool in (
            tools.assign_issue,
            tools.update_inquiry,
            tools.link_inquiries,
            tools.update_link,
            tools.unlink_inquiries,
        ):
            server.add_tool(tool, annotations=update)


class _GraphTools:
    def __init__(self, get_client: ClientProvider) -> None:
        self.get_client = get_client

    @tool_errors
    def describe_schema(self) -> dict[str, object]:
        """Discover inquiry kinds, editable fields, and relationship directions.

        Returns:
          result: Kinds, edge definitions, filter operators and allowed fields.

        """
        return {
            "kinds": list(KIND_TO_CLASS),
            "edges": self.get_client().get("/api/meta/edges"),
            "filter_operators": FILTER_OPS,
            "editable_fields": get_args(cast(object, EditableField.__value__)),
            "creation_fields_by_kind": {
                kind: sorted(fields) for kind, fields in _CREATE_FIELDS.items()
            },
        }

    @tool_errors
    def get_related_inquiries(
        self,
        ref: Text,
        *,
        direction: Literal["outbound", "inbound"] = "outbound",
        relation: Edge.Kind | None = None,
        limit: PageSize = 20,
        offset: Offset = 0,
    ) -> dict[str, object]:
        """Page through one hop of the graph in relationship and record ID order.

        Args:
          ref: Inquiry UUID or Kind#number reference.
          direction: Follow outgoing edges or incoming backlinks.
          relation: Relationship kind.
          limit: Maximum items to return.
          offset: Number of items to skip.

        Returns:
          result: Related records with their edge kinds and the next offset.

        """
        _, _, detail = self.get_client().get_inquiry(parse_ref(ref))
        key = "edges" if direction == "outbound" else "backlinks"
        groups = from_plain(detail[key], dict[str, list[dict[str, object]]])
        items = [
            {"relation": edge_kind, "record": peer}
            for edge_kind, peers in sorted(groups.items())
            if relation is None or edge_kind == relation
            for peer in sorted(peers, key=lambda row: str(row.get("id", "")))
        ]
        return {
            "items": items[offset : offset + limit],
            "next_offset": offset + limit if offset + limit < len(items) else None,
        }

    @tool_errors
    def list_changes(
        self,
        *,
        ref: str | None = None,
        since: str | None = None,
        after_id: UUID | None = None,
        actor: str | None = None,
        kind: Change.Kind | None = None,
        limit: PageSize = 20,
    ) -> dict[str, object]:
        """Read recent audit entries. Pass next_after_id as after_id to page back.

        Args:
          ref: Inquiry UUID or Kind#number reference.
          since: Lower time bound for audit entries.
          after_id: Last change ID from the previous page.
          actor: Restrict changes to this actor.
          kind: Restrict entries to this change kind.
          limit: Maximum items to return.

        Returns:
          result: Brief audit entries and a cursor for older changes.

        """
        subject_id = (
            None if ref is None else self.get_client().resolve_id(parse_ref(ref))[1]
        )
        changes = from_plain(
            self.get_client().get(
                "/api/change_log",
                params={
                    "subject_id": subject_id,
                    "since": since,
                    "after_id": after_id,
                    "actor": actor,
                    "kind": kind,
                    "limit": limit,
                    "brief": True,
                },
            ),
            list[dict[str, object]],
        )
        return {
            "changes": changes,
            "next_after_id": changes[-1]["id"] if len(changes) == limit else None,
        }

    @tool_errors
    def create_subissue(
        self,
        parent: Text,
        title: Text,
        *,
        description: str | None = None,
        validation: str | None = None,
        priority: Annotated[int, Field(ge=0)] | None = None,
        idempotency_key: UUID | None = None,
    ) -> dict[str, str]:
        """Create an Issue and attach it to a broader Issue in one transaction.

        Args:
          parent: Broader issue reference.
          title: Record title.
          description: Longer description of the record.
          validation: How to verify the work.
          priority: Nonnegative priority.
          idempotency_key: Reuse this UUID when retrying the same request.

        Returns:
          result: UUID of the new issue.

        """
        parent_id = resolve_issue(self.get_client(), parent)
        uid = self.get_client().submit(
            "Issue",
            {
                "title": title,
                "description": description,
                "validation": validation,
                "priority": priority,
                "narrows": [[str(parent_id), None]],
                "idempotency_key": str(idempotency_key) if idempotency_key else None,
            },
        )
        return {"id": str(uid)}

    @tool_errors
    def add_issue_dependency(self, issue: Text, prerequisite: Text) -> dict[str, bool]:
        """Record that issue requires prerequisite to finish first.

        Args:
          issue: Issue reference.
          prerequisite: Issue that must finish first.

        Returns:
          result: Flags indicating whether the dependency was created or changed.

        """
        result = self.get_client().add_edge(
            resolve_issue(self.get_client(), issue),
            resolve_issue(self.get_client(), prerequisite),
            "requires",
            actor="",
        )
        return {"created": result.created, "changed": result.changed}

    @tool_errors
    def assign_issue(
        self,
        issue: Text,
        owner: Text,
        expected_owner: str | None,
    ) -> dict[str, object]:
        """Assign an Issue if its current owner matches expected_owner. Use null for an unowned Issue.

        Args:
          issue: Issue reference.
          owner: New owner.
          expected_owner: Current owner, or null if unassigned.

        Returns:
          result: Issue UUID and new owner.

        """
        uid = resolve_issue(self.get_client(), issue)
        self.get_client().transition_owner(
            uid,
            expected_from=expected_owner,
            to=owner,
            actor="",
        )
        return {"id": str(uid), "owner": owner}

    @tool_errors
    def create_artifact(
        self,
        kind: ArtifactKind,
        title: Text,
        *,
        description: str | None = None,
        labels: list[str] | None = None,
        fields: dict[str, JsonValue] | None = None,
        idempotency_key: UUID | None = None,
    ) -> dict[str, str]:
        """Create a generic Artifact, Paper, WebResult, or WebSearch with kind-specific fields.

        Args:
          kind: Type of artifact to create.
          title: Record title.
          description: Longer description of the record.
          labels: Tags to apply.
          fields: Additional creation fields listed by describe_schema for this kind.
          idempotency_key: Reuse this UUID when retrying the same request.

        Returns:
          result: Kind and UUID of the new record.

        """
        record = _NewRecord(
            kind=kind,
            title=title,
            description=description,
            labels=labels,
            fields=fields or {},
            idempotency_key=idempotency_key,
        )
        return {"kind": kind, "id": str(self.get_client().submit(kind, record.body()))}

    @tool_errors
    def update_inquiry(
        self,
        ref: Text,
        field: EditableField,
        value: JsonValue,
        *,
        reason: str = "",
    ) -> dict[str, str]:
        """Set one editable inquiry field, with an optional reason for the audit log.

        Args:
          ref: Inquiry UUID or Kind#number reference.
          field: Field to change.
          value: Replacement value.
          reason: Explanation to include in the audit log.

        Returns:
          result: Inquiry UUID and edited field name.

        """
        _, uid = self.get_client().resolve_id(parse_ref(ref))
        self.get_client().edit(uid, field, value, actor="", reason=reason)
        return {"id": str(uid), "field": field}

    @tool_errors
    def link_inquiries(
        self,
        source: Text,
        target: Text,
        relation: Edge.Kind,
        *,
        note: str = "",
        priority: Annotated[int, Field(ge=0)] | None = None,
        valence: Annotated[float, Field(ge=-1, le=1)] | None = None,
        labels: list[str] | None = None,
    ) -> dict[str, bool]:
        """Add a real Trackinizer edge from source to target, optionally setting annotations.

        Args:
          source: Inquiry where the edge starts.
          target: Inquiry where the edge ends.
          relation: Relationship kind.
          note: Annotation text for the edge.
          priority: Nonnegative priority.
          valence: Edge weight from -1 to 1.
          labels: Tags to apply.

        Returns:
          result: Flags indicating whether the edge was created or changed.

        """
        _, source_id = self.get_client().resolve_id(parse_ref(source))
        _, target_id = self.get_client().resolve_id(parse_ref(target))
        result = self.get_client().add_edge(
            source_id,
            target_id,
            relation,
            actor="",
            note=note,
            priority=priority,
            valence=valence,
            labels=labels or (),
        )
        return {"created": result.created, "changed": result.changed}

    @tool_errors
    def update_link(
        self,
        source: Text,
        target: Text,
        relation: Edge.Kind,
        field: Literal["note", "priority", "valence", "labels"],
        value: JsonValue,
    ) -> dict[str, str]:
        """Update a single annotation on an existing relationship.

        Args:
          source: Inquiry where the edge starts.
          target: Inquiry where the edge ends.
          relation: Relationship kind.
          field: Field to change.
          value: Replacement value.

        Returns:
          result: Relationship kind and edited annotation name.

        """
        _, source_id = self.get_client().resolve_id(parse_ref(source))
        _, target_id = self.get_client().resolve_id(parse_ref(target))
        self.get_client().put(
            f"/api/edges/{source_id}/{relation}/{target_id}/{field}",
            body={"value": value, "actor": ""},
        )
        return {"relation": relation, "field": field}

    @tool_errors
    def unlink_inquiries(
        self,
        source: Text,
        target: Text,
        relation: Edge.Kind,
    ) -> dict[str, bool]:
        """Remove one directed relationship between existing inquiries.

        Args:
          source: Inquiry where the edge starts.
          target: Inquiry where the edge ends.
          relation: Relationship kind.

        Returns:
          result: Confirmation that the edge was removed.

        """
        _, source_id = self.get_client().resolve_id(parse_ref(source))
        _, target_id = self.get_client().resolve_id(parse_ref(target))
        self.get_client().remove_edge(source_id, target_id, relation, actor="")
        return {"removed": True}

    @tool_errors
    def get_belief_assessment(self, ref: Text) -> dict[str, object]:
        """Read a Belief's stated judgement and confidence, plus its derived confidence.

        Args:
          ref: Belief reference.

        Returns:
          result: Belief UUID, judgement, stated confidence and derived confidence.

        """
        kind, uid, detail = self.get_client().get_inquiry(parse_ref(ref))
        if kind != "Belief":
            raise ValueError("reference must name a Belief")
        record = from_plain(detail["self"], dict[str, object])
        return {
            "id": str(uid),
            "judgement": record.get("judgement"),
            "confidence": record.get("confidence"),
            "derived_confidence": self.get_client().derived_confidence(uid),
        }

    @tool_errors
    def query_experiment_metrics(
        self,
        ref: Text,
        *,
        masks: Annotated[list[MetricMaskClause], Field(max_length=20)] | None = None,
        sort: Literal["asc", "desc"] | None = None,
        limit: PageSize = 20,
        offset: Offset = 0,
    ) -> dict[str, object]:
        """Read bounded experiment metric points. Sort applies to the point values.

        Args:
          ref: Experiment reference.
          masks: Clauses filtering the metric points.
          sort: Ascending or descending order by value.
          limit: Maximum items to return.
          offset: Number of items to skip.

        Returns:
          result: Matching points and the next page offset.

        """
        uid = resolve_kind(self.get_client(), ref, "Experiment")
        points = self.get_client().query_metrics(
            uid,
            masks=masks or (),
            sort=sort,
            limit=limit,
            offset=offset,
        )
        return {
            "points": [point.model_dump(mode="json") for point in points],
            "next_offset": offset + limit if len(points) == limit else None,
        }

    @tool_errors
    def get_inquiry_cost(
        self,
        ref: Text,
        *,
        include_related: bool = False,
    ) -> dict[str, float]:
        """Read the inquiry's tracked USD costs, optionally including related rows.

        Args:
          ref: Inquiry UUID or Kind#number reference.
          include_related: Include costs from related records.

        Returns:
          result: Tracked costs in USD by category.

        """
        _, uid = self.get_client().resolve_id(parse_ref(ref))
        return self.get_client().inquiry_cost(uid, deep=include_related)

    @tool_errors
    def create_inquiry_batch(
        self,
        items: Annotated[list[_NewRecord], Field(min_length=1, max_length=20)],
        *,
        edges: Annotated[list[BatchEdge], Field(max_length=40)] | None = None,
    ) -> dict[str, object]:
        """Create records and relationships atomically. Edge indexes are zero-based into items.

        Args:
          items: Records in submission order.
          edges: Links using zero-based positions in items.

        Returns:
          result: Record UUIDs in submission order.

        """
        ids = self.get_client().submit_batch(
            [(item.kind, item.body()) for item in items],
            edges=[
                edge.model_dump(mode="json", exclude_none=True) for edge in edges or ()
            ],
        )
        return {"ids": [str(uid) for uid in ids]}
