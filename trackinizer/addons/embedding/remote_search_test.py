"""Exercise the real sweep, pgvector index and web search with a fake provider."""

from __future__ import annotations

from contextlib import suppress
from functools import partial
from types import SimpleNamespace
from typing import TYPE_CHECKING, Final, cast, override
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import asyncio

from fastapi import FastAPI, Request
from treekle import json_loads

import httpx2
import pytest

from trackinizer.addons.addon import ServerContext
from trackinizer.addons.deployment import deployment_config, supervise
from trackinizer.addons.embedding.sweep import Sweep, SweepState, sweep_once
from trackinizer.server import web
from trackinizer.server.access_policy import DefaultPolicy
from trackinizer.server.auth import AuthIdentity
from trackinizer.server.config import Config
from trackinizer.server.store.core import Store


if TYPE_CHECKING:
    from trackinizer.lib.postgres import DatabaseEngine
    from trackinizer.server.access_policy import Principal, ResourceKind
    from trackinizer.server.store.search import VectorSearch
    from trackinizer.wire.wire_sessions import SearchMode


_VIEWER: Final = AuthIdentity(
    user_id=UUID("55555555-5555-5555-5555-555555555555"),
    api_key_id=None,
    email="viewer@example.com",
    role="viewer",
)


class _OwnIssues(DefaultPolicy):
    @override
    def read_filter(
        self,
        kind: ResourceKind,
        alias: str,
        *,
        params: list[object],
        principal: Principal,
    ) -> str:
        del kind
        params.append(principal.email)
        return f"{alias}.account = ${len(params)}"


async def _issue(store: Store, title: str, description: str, *, owner: str) -> UUID:
    issue = uuid4()
    async with store.engine.acquire() as conn:
        await conn.execute(
            "INSERT INTO inquiries (id, kind, seq, status, account, title, description) "
            "VALUES ($1, 'Issue', nextval('seq_issue'), 'active', $2, $3, $4)",
            issue,
            owner,
            title,
            description,
        )
    return issue


async def _search(
    store: Store,
    arm: VectorSearch | None,
    query: str,
    *,
    mode: SearchMode = "fused",
) -> tuple[bool, bool, list[tuple[str, str]]]:
    app = FastAPI()
    app.state.store = store
    app.state.engine = store.engine
    app.state.config = Config()
    app.state.vector_search = arm
    request = cast("Request", SimpleNamespace(app=app, state=SimpleNamespace()))
    response = await web.web_search_inquiries(
        request,
        q=query,
        identity=_VIEWER,
        mode=mode,
        kind="Issue",
        limit=1,
    )
    hits = cast("list[dict[str, str]]", response["hits"])
    return (
        response["semantic"] is True,
        response["degraded"] is True,
        [(hit["inquiry_id"], hit["source"]) for hit in hits],
    )


@pytest.mark.db_pglite
@pytest.mark.asyncio(loop_scope="session")
async def test_remote_search_warms_backfills_filters_and_recovers(
    pglite_engine: DatabaseEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TRACKINIZER_EMBEDDING_PROVIDER", "voyage")
    monkeypatch.setenv("TRACKINIZER_EMBEDDING_DIM", "1024")
    deployment = deployment_config(
        "trackinizer.addons.embedding.remote_deployment.remote_embeddings",
        overrides=["embedding.model.retries=0"],
    ).make()
    store = Store(pglite_engine, access_policy=_OwnIssues())
    await store.bootstrap(addon_migrations=deployment.migrations())
    old = await _issue(store, "Orchard", "apple harvest", owner=_VIEWER.email)
    _ = await _issue(store, "Secret", "apple harvest", owner="other@example.com")
    async with store.engine.acquire() as conn:
        await conn.execute(
            "INSERT INTO inquiries (id, kind, seq, status, account, title, "
            "agentsession_audience) "
            "VALUES (gen_random_uuid(), 'AgentSession', nextval('seq_agentsession'), "
            "'active', $1, 'private transcript', 'private')",
            _VIEWER.email,
        )
        await conn.execute(
            "INSERT INTO session_records (session_id, part, idx, kind, payload, text) "
            "SELECT id, 0, 0, 'UserMessage', '{}'::json, 'private transcript' "
            "FROM inquiries WHERE kind = 'AgentSession'",
        )
    [sweep] = deployment.manifest("embedding").server_services
    assert isinstance(sweep, Sweep)
    arm = deployment.vector_search
    provider_available = False
    started = asyncio.Event()
    resume_warmup = asyncio.Event()
    sent_documents: list[str] = []

    async def provider(request: httpx2.Request) -> httpx2.Response:
        body = json_loads(request.content.decode(), dict[str, object])
        texts = cast("list[str]", body["input"])
        if not provider_available:
            if started.is_set() and texts == ["warm"]:
                await resume_warmup.wait()
            else:
                started.set()
                return httpx2.Response(503, content="private provider error")
        # A provider call can take a DB slot of its own. On PGlite's single
        # connection this stalls if the sweep or nearest arm still holds it.
        async with pglite_engine.acquire() as conn:
            assert await conn.fetchval("SELECT 1") == 1
        if body["input_type"] == "document":
            sent_documents.extend(texts)
        return httpx2.Response(
            200,
            json={
                "data": [
                    {"index": index, "embedding": [*_project(text), *([0] * 1021)]}
                    for index, text in enumerate(texts)
                ],
            },
        )

    context = ServerContext(
        store=store,
        host_idle_sec=lambda _: 0.0,
        hosts_changed=lambda _: None,
        host_closed=AsyncMock(),
    )
    with patch.object(
        httpx2,
        "AsyncClient",
        side_effect=partial(
            httpx2.AsyncClient,
            transport=httpx2.MockTransport(provider),
        ),
    ):
        task = asyncio.create_task(
            supervise("remote-test", partial(sweep.run, context), backoff_sec=0.01),
        )
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            assert await _search(store, arm, "harvest") == (
                False,
                True,
                [(str(old), "fts")],
            )
            provider_available = True
            resume_warmup.set()
            await asyncio.wait_for(sweep.loaded.wait(), timeout=5)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        state = await _drain(sweep, store, SweepState())
        assert await _search(store, arm, "fruit gathering", mode="vector") == (
            True,
            False,
            [(str(old), "semantic")],
        )
        assert await _search(store, arm, "harvest") == (
            True,
            False,
            [(str(old), "both")],
        )
        new = await _issue(store, "Estuary", "tidal wetlands", owner=_VIEWER.email)
        async with store.engine.acquire() as conn:
            await conn.execute(
                "UPDATE inquiries SET title = 'Updated orchard' WHERE id = $1",
                old,
            )
        _ = await _drain(sweep, store, state)
        assert await _search(store, arm, "shore habitat", mode="vector") == (
            True,
            False,
            [(str(new), "semantic")],
        )
        provider_available = False
        assert await _search(store, arm, "harvest") == (
            False,
            True,
            [(str(old), "fts")],
        )
        provider_available = True
        assert await _search(store, arm, "harvest") == (
            True,
            False,
            [(str(old), "both")],
        )

    assert set(sent_documents) == {
        "Orchard\n\napple harvest",
        "Secret\n\napple harvest",
        "Updated orchard\n\napple harvest",
        "Estuary\n\ntidal wetlands",
    }


def _project(text: str) -> list[int]:
    if "Secret" in text or "fruit gathering" in text:
        return [1, 0, 0]
    if "shore habitat" in text or "wetlands" in text:
        return [0, 0, 1]
    return [1, 1, 0]


async def _drain(sweep: Sweep, store: Store, state: SweepState) -> SweepState:
    while (
        state := await sweep_once(
            store.engine,
            model=sweep.model,
            settings=sweep.settings,
            state=state,
            slice_units=sweep.slice_units,
        )
    ).worked:
        pass
    return state


if __name__ == "__main__":
    from trackinizer.lib.testing.runner import test_main

    test_main(__file__)
