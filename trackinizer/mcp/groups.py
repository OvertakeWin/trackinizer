"""Optional session, workspace, and operations tools."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID  # noqa: TC003 -- MCP tool schema.

import base64

from pydantic import BaseModel, ConfigDict, Field

from trackinizer.mcp.common import (
    ClientProvider,
    Offset,
    PageSize,
    Text,
    resolve_kind,
    tool_errors,
)
from trackinizer.trax.canvas import show_operation
from trackinizer.trax.grammar import parse_ref
from trackinizer.wire.wire_host_job import Chunk
from trackinizer.wire.wire_session_ir import ReadRecordsResponse, session_records_path
from trackinizer.wire.wire_sessions import SESSIONS_PATH, SessionAgent


if TYPE_CHECKING:
    from collections.abc import Sequence

    from mcp.server import MCPServer


type ToolGroup = Literal["sessions", "workspaces", "operations"]
type JobID = Annotated[int, Field(ge=1)]
type JobKind = Literal["host", "gpu"]


def _page(items: Sequence[object], limit: int, offset: int) -> dict[str, object]:
    end = offset + limit
    return {
        "items": items[offset:end],
        "next_offset": end if end < len(items) else None,
    }


class _Show(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["show"]
    visual_type: Text
    record: str | None = None
    params: dict[str, str | int | bool] | None = None


class _Highlight(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["highlight"]
    refs: list[str] = Field(max_length=50)


type CanvasUpdate = Annotated[_Show | _Highlight, Field(discriminator="kind")]


class _SessionTools:
    def __init__(self, get_client: ClientProvider) -> None:
        self.get_client = get_client

    @tool_errors
    def list_sessions(
        self,
        *,
        days: Annotated[int, Field(ge=1, le=365)] = 14,
        limit: PageSize = 20,
    ) -> dict[str, object]:
        """List your recent and live sessions with their host, workspace, and issue context."""
        return {
            "result": self.get_client().get(
                SESSIONS_PATH, params={"days": days, "limit": limit}
            )
        }

    @tool_errors
    def get_session(self, ref: Text) -> dict[str, object]:
        """Read an AgentSession and its available capture parts."""
        kind, uid, detail = self.get_client().get_inquiry(parse_ref(ref))
        if kind != "AgentSession":
            raise ValueError("reference must name an AgentSession")
        return {
            "id": str(uid),
            "detail": detail,
            "parts": [
                part.model_dump(mode="json")
                for part in self.get_client().read_session_parts(uid)
            ],
        }

    @tool_errors
    def get_session_records(
        self,
        ref: Text,
        *,
        part: Annotated[int, Field(ge=-1)] = 0,
        after_idx: Annotated[int, Field(ge=-1)] = -1,
        limit: PageSize = 20,
    ) -> dict[str, object]:
        """Read one page of plaintext session records after an exclusive record index."""
        uid = resolve_kind(self.get_client(), ref, "AgentSession")
        raw = self.get_client().get(
            session_records_path(uid),
            params={
                "part": part,
                "after_idx": after_idx,
                "limit": limit,
                "plaintext_only": True,
            },
        )
        records = ReadRecordsResponse.model_validate(raw).records
        return {
            "part": part,
            "records": [
                {
                    "idx": record.idx,
                    "kind": record.kind,
                    "model": record.model,
                    "text": record.text[:4000],
                    "truncated": len(record.text) > 4000,
                }
                for record in records
            ],
            "next_after_idx": records[-1].idx if len(records) == limit else None,
        }

    @tool_errors
    def send_session_message(
        self,
        target: Text,
        text: Text,
        *,
        idempotency_key: UUID | None = None,
    ) -> dict[str, object]:
        """Send a message as the authenticated account to a live agent such as lead#42."""
        delivered = self.get_client().message_agent(
            SessionAgent.parse(target), text, key=idempotency_key
        )
        return {"delivered": [str(uid) for uid in delivered]}


class _WorkspaceTools:
    def __init__(self, get_client: ClientProvider) -> None:
        self.get_client = get_client

    @tool_errors
    def list_workspaces(
        self, *, limit: PageSize = 20, offset: Offset = 0
    ) -> dict[str, object]:
        """List the account's workspaces, including hidden workspaces."""
        return _page(list(self.get_client().list_workspaces()), limit, offset)

    @tool_errors
    def list_canvases(
        self, *, limit: PageSize = 20, offset: Offset = 0
    ) -> dict[str, object]:
        """List the account's canvases, newest changes first."""
        return _page(list(self.get_client().list_canvases()), limit, offset)

    @tool_errors
    def get_canvas(self, canvas_id: UUID) -> dict[str, object]:
        """Read a canvas's revision, visuals, and focus."""
        return dict(self.get_client().read_canvas(canvas_id))

    @tool_errors
    def update_canvas(
        self, canvas_id: UUID, operation: CanvasUpdate
    ) -> dict[str, object]:
        """Show a visual or highlight inquiry references on a canvas."""
        if isinstance(operation, _Highlight):
            ids = [
                uid
                for _, uid in self.get_client().resolve_ids(
                    [parse_ref(ref) for ref in operation.refs]
                )
            ]
            return dict(self.get_client().highlight(canvas_id, ids=ids))
        ref = operation.record
        uid = (
            self.get_client().resolve_id(parse_ref(ref))[1] if ref is not None else None
        )
        return dict(
            self.get_client().apply_canvas_operation(
                canvas_id,
                operation=show_operation(
                    operation.visual_type, record_id=uid, params=operation.params
                ),
            )
        )


class _OperationsTools:
    def __init__(self, get_client: ClientProvider) -> None:
        self.get_client = get_client

    @tool_errors
    def list_hosts(
        self, *, limit: PageSize = 20, offset: Offset = 0
    ) -> dict[str, object]:
        """List hosts visible to the authenticated account."""
        return _page(
            [host.model_dump(mode="json") for host in self.get_client().list_hosts()],
            limit,
            offset,
        )

    @tool_errors
    def list_jobs(
        self,
        kind: JobKind = "host",
        *,
        limit: PageSize = 20,
        offset: Offset = 0,
    ) -> dict[str, object]:
        """List the caller's host or direct GPU jobs, newest first."""
        jobs = (
            self.get_client().host_job_list().jobs
            if kind == "host"
            else self.get_client().job_list().jobs
        )
        return _page(
            [job.model_dump(mode="json", exclude={"argv", "remote"}) for job in jobs],
            limit,
            offset,
        )

    @tool_errors
    def get_job(self, job_id: JobID, kind: JobKind = "host") -> dict[str, object]:
        """Get details for a host or direct GPU job."""
        job = (
            self.get_client().host_job_view(job_id)
            if kind == "host"
            else self.get_client().job_view(job_id)
        )
        return {
            "kind": kind,
            "job": job.model_dump(mode="json", exclude={"argv", "remote"}),
        }

    @tool_errors
    def read_job_log(
        self,
        job_id: JobID,
        *,
        offset: Offset = 0,
        limit_bytes: Annotated[int, Field(ge=1, le=16_384)] = 4096,
    ) -> dict[str, object]:
        """Read a bounded chunk of a connected host job's log without waiting."""
        reply = self.get_client().host_job_log(job_id, offset=offset, wait=0).reply
        if not isinstance(reply, Chunk):
            return {"reply": reply.model_dump(mode="json")}
        data = base64.b64decode(reply.data_b64)[:limit_bytes]
        end = reply.offset + len(data)
        return {
            "text": data.decode("utf-8", errors="replace"),
            "next_offset": end,
            "ended": reply.ended and end >= reply.size,
        }

    @tool_errors
    def get_code_snapshot(
        self,
        ref: Text,
        *,
        limit: PageSize = 20,
        offset: Offset = 0,
    ) -> dict[str, object]:
        """Read snapshot metadata and a page of file paths and digests."""
        _, uid = self.get_client().resolve_id(parse_ref(ref))
        snapshot = self.get_client().code_snapshot(uid)
        if snapshot is None:
            return {"snapshot": None}
        files = [file.model_dump(mode="json") for file in snapshot.files]
        return {
            "snapshot": snapshot.model_dump(mode="json", exclude={"files"}),
            "files": _page(files, limit, offset),
        }


def register_groups(
    server: MCPServer[None],
    get_client: ClientProvider,
    groups: tuple[ToolGroup, ...],
    *,
    allow_writes: bool,
) -> None:
    """Register the selected optional capabilities."""
    from mcp.types import ToolAnnotations  # noqa: PLC0415 -- optional SDK

    read = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    if "sessions" in groups:
        sessions = _SessionTools(get_client)
        for tool in (
            sessions.list_sessions,
            sessions.get_session,
            sessions.get_session_records,
        ):
            server.add_tool(tool, annotations=read)
        if allow_writes:
            server.add_tool(
                sessions.send_session_message,
                annotations=ToolAnnotations(destructive_hint=False),
            )
    if "workspaces" in groups:
        workspaces = _WorkspaceTools(get_client)
        for tool in (
            workspaces.list_workspaces,
            workspaces.list_canvases,
            workspaces.get_canvas,
        ):
            server.add_tool(tool, annotations=read)
        if allow_writes:
            server.add_tool(
                workspaces.update_canvas,
                annotations=ToolAnnotations(destructive_hint=True),
            )
    if "operations" in groups:
        operations = _OperationsTools(get_client)
        for tool in (
            operations.list_jobs,
            operations.get_job,
            operations.read_job_log,
            operations.get_code_snapshot,
        ):
            server.add_tool(tool, annotations=read)
        if allow_writes:
            server.add_tool(operations.list_hosts, annotations=read)
