"""The MCP adapter's tool and authorization boundaries."""

from types import SimpleNamespace

import asyncio
import sys

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult
from treekle import from_plain

import httpx2
import pytest

from trackinizer.client.client import Client
from trackinizer.mcp import server
from trackinizer.mcp.tools import make_server


def test_write_tools_require_opt_in() -> None:
    with Client("http://127.0.0.1:8765") as client:
        tools = asyncio.run(make_server(client).list_tools())
        writable = asyncio.run(make_server(client, allow_writes=True).list_tools())
    assert {tool.name for tool in tools} == {
        "list_inquiries",
        "get_inquiry",
        "next_issue",
        "search_inquiries",
        "search_sessions",
        "describe_schema",
        "get_related_inquiries",
        "list_changes",
        "get_belief_assessment",
        "query_experiment_metrics",
        "get_inquiry_cost",
    }

    assert all(tool.annotations and tool.annotations.read_only_hint for tool in tools)
    assert {tool.name for tool in writable} - {tool.name for tool in tools} == {
        "create_issue",
        "create_belief",
        "create_experiment",
        "create_codechange",
        "link_evidence",
        "claim_next_issue",
        "record_issue_output",
        "transition_issue",
        "release_issue",
        "file_issue_result",
        "create_subissue",
        "add_issue_dependency",
        "assign_issue",
        "create_artifact",
        "update_inquiry",
        "link_inquiries",
        "update_link",
        "unlink_inquiries",
        "create_inquiry_batch",
    }


@pytest.mark.parametrize(
    ("role", "allow_writes"),
    [("viewer", False), ("writer", True)],
)
def test_stdio_preserves_the_upstream_port(
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    allow_writes: bool,
) -> None:
    monkeypatch.setenv("TRACKINIZER_URL", "http://127.0.0.1:18765")
    monkeypatch.setattr(sys, "argv", ["trackinizer-mcp"])

    def check_role(client: Client, *, require_key: bool) -> bool:
        assert client.base_url == "http://127.0.0.1:18765"
        assert require_key is False
        return role == "writer"

    def capture(client: Client, **options: object) -> SimpleNamespace:
        assert client.base_url == "http://127.0.0.1:18765"
        assert options["allow_writes"] is allow_writes
        return SimpleNamespace(run=lambda: None)

    monkeypatch.delenv("TRACKINIZER_TOKEN", raising=False)
    monkeypatch.delenv("TRACKINIZER_TOKEN_FILE", raising=False)
    monkeypatch.setattr(server, "key_can_write", check_role)
    monkeypatch.setattr(server, "make_server", capture)
    assert server.main() == 0


def test_optional_groups_keep_writes_separately_gated() -> None:
    groups = ("sessions", "workspaces", "operations")
    with Client("http://127.0.0.1:8765") as client:
        core = {t.name for t in asyncio.run(make_server(client).list_tools())}
        enabled = asyncio.run(make_server(client, groups=groups).list_tools())
        write_enabled = asyncio.run(
            make_server(client, groups=groups, allow_writes=True).list_tools(),
        )
        core_writes = {
            t.name
            for t in asyncio.run(make_server(client, allow_writes=True).list_tools())
        }
    extra_reads = {t.name for t in enabled} - core
    assert extra_reads == {
        "list_sessions",
        "get_session",
        "get_session_records",
        "list_workspaces",
        "list_canvases",
        "get_canvas",
        "list_jobs",
        "get_job",
        "read_job_log",
        "get_code_snapshot",
    }
    assert {t.name for t in write_enabled} - core_writes - extra_reads == {
        "send_session_message",
        "update_canvas",
        "list_hosts",
    }
    assert all("self" not in t.input_schema["properties"] for t in write_enabled)


def test_next_issue_reads_and_write_refusal_reaches_caller() -> None:
    requests: list[tuple[str, str]] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append((request.method, request.url.path))
        assert request.headers["Authorization"] == "Bearer viewer-test-token"
        if request.method == "GET":
            return httpx2.Response(
                200,
                content=b"null",
                headers={"Content-Type": "application/json"},
            )
        return httpx2.Response(403, json={"detail": "writer role required"})

    async def exercise(server: MCPServer[None]) -> None:
        await server.call_tool("next_issue", {})
        with pytest.raises(ToolError, match=r"403.*writer role required"):
            await server.call_tool("create_issue", {"title": "Out of scope"})

    with Client(
        "http://127.0.0.1:8765",
        api_key="viewer-test-token",
        transport=httpx2.MockTransport(respond),
    ) as client:
        asyncio.run(exercise(make_server(client, allow_writes=True)))
    assert requests == [
        ("GET", "/api/inquiries/next_issue"),
        ("POST", "/api/inquiries/issue"),
    ]


def test_optional_adapters_use_bounded_and_typed_api_requests() -> None:
    uid = "00000000-0000-4000-8000-000000000001"
    job = {
        "id": 5,
        "host": "worker",
        "state": "completed",
        "gpus": 0,
        "memory_mb": 128,
        "minutes": 1,
        "label": "unit test",
        "argv": ["test"],
        "remote": "",
        "ref": "",
        "commit": "",
        "exit_code": 0,
        "reason": "",
        "created_at": "2026-01-01T00:00:00Z",
        "queued_at": None,
        "started_at": None,
        "ended_at": None,
    }
    replies: dict[str, object] = {
        "/api/sessions": {"sessions": [], "issues": [], "more": False},
        f"/api/web/lookup/{uid}": {"kind": "AgentSession"},
        f"/api/web/get/{uid}": {"self": {"kind": "AgentSession"}},
        f"/api/sessions/{uid}/parts": {"parts": []},
        f"/api/sessions/{uid}/records": {
            "part": 1,
            "records": [{"idx": 3, "kind": "message", "text": "x" * 5000}],
        },
        "/api/messages": {"delivered": [uid]},
        "/api/workspaces": [{"id": uid, "title": "Workspace"}],
        "/api/canvases": [{"id": uid, "name": "Canvas"}],
        f"/api/canvases/{uid}": {"revision": 2},
        f"/api/canvases/{uid}/operations": {"revision": 3},
        "/api/hosts": {"hosts": []},
        "/api/addons/jobs/host-jobs": {"jobs": [job]},
        "/api/addons/jobs/host-jobs/5": job,
        "/api/addons/jobs/host-jobs/5/log": {
            "reply": {
                "kind": "chunk",
                "data_b64": "YWJjZGVm",
                "offset": 5,
                "size": 11,
                "ended": True,
            },
        },
        f"/api/code/records/{uid}/snapshot": {
            "record_id": uid,
            "parent_record_id": None,
            "private": False,
            "file_count": 1,
            "total_bytes": 3,
            "partial": "",
            "updated_at": "2026-01-01T00:00:00Z",
            "files": [{"path": "a.txt", "sha256": "a" * 64, "size": 3}],
        },
    }
    requests: dict[str, httpx2.Request] = {}

    def respond(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        requests[path] = request
        return httpx2.Response(200, json=replies[path])

    async def exercise(server: MCPServer[None]) -> None:
        async def call(tool: str, **args: object) -> dict[str, object]:
            result = await server.call_tool(tool, args)
            assert isinstance(result, CallToolResult)
            content: object = getattr(result, "structured_content", None)
            return from_plain(content, dict[str, object])

        await call("list_sessions", limit=3)
        assert (await call("get_session", ref=uid))["parts"] == []
        records = await call(
            "get_session_records",
            ref=uid,
            part=1,
            after_idx=2,
            limit=1,
        )
        assert records["next_after_idx"] == 3
        assert records["records"] == [
            {
                "idx": 3,
                "kind": "message",
                "text": "x" * 4000,
                "model": None,
                "truncated": True,
            },
        ]
        assert (await call("send_session_message", target="lead#42", text="Test"))[
            "delivered"
        ] == [uid]
        assert (await call("list_workspaces"))["items"] == replies["/api/workspaces"]
        assert (await call("list_canvases"))["items"] == replies["/api/canvases"]
        assert await call("get_canvas", canvas_id=uid) == {"revision": 2}
        assert await call(
            "update_canvas",
            canvas_id=uid,
            operation={"kind": "show", "visual_type": "trax.timeline", "record": uid},
        ) == {"revision": 3}
        assert (await call("list_hosts"))["items"] == []
        assert (await call("list_jobs"))["items"]
        assert (await call("get_job", job_id=5))["job"]
        assert await call("read_job_log", job_id=5, offset=5, limit_bytes=3) == {
            "text": "abc",
            "next_offset": 8,
            "ended": False,
        }
        snapshot = await call("get_code_snapshot", ref=uid)
        assert snapshot["files"] == {
            "items": [{"path": "a.txt", "sha256": "a" * 64, "size": 3}],
            "next_offset": None,
        }

    with Client(
        "http://127.0.0.1:8765",
        transport=httpx2.MockTransport(respond),
    ) as client:
        asyncio.run(
            exercise(
                make_server(
                    client,
                    allow_writes=True,
                    groups=("sessions", "workspaces", "operations"),
                ),
            ),
        )
    assert (
        requests[f"/api/sessions/{uid}/records"].url.params["plaintext_only"] == "True"
    )
    assert requests[f"/api/sessions/{uid}/records"].url.params["limit"] == "1"
    assert requests["/api/messages"].method == "POST"
    assert requests[f"/api/canvases/{uid}/operations"].method == "POST"


if __name__ == "__main__":
    from trackinizer.lib.testing.runner import test_main

    test_main(__file__)
