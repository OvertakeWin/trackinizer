# trackinizer🐾

[![PyPI version](https://img.shields.io/pypi/v/trackinizer.svg)](https://pypi.org/project/trackinizer/)
[![CI](https://github.com/rekursiv-ai/trackinizer/actions/workflows/package-validation.yml/badge.svg?branch=main)](https://github.com/rekursiv-ai/trackinizer/actions/workflows/package-validation.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](pyproject.toml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Discord](https://img.shields.io/discord/1530237005311639592?logo=discord&logoColor=white&label=Discord&color=5865F2)](https://discord.gg/2GZFPPvCqn)

Epistemological database for agent and human efforts, beliefs, and findings.

<a href="https://media.rekursiv.ai/trackinizer-demo/83c919efb291ecd6deaa2ec0/demo.mp4"><img src="https://raw.githubusercontent.com/rekursiv-ai/trackinizer/main/trackinizer/docs/screenshots/demo.webp" width="640" alt="A 5,000-node graph grows in the order it was made, grouped by root"></a>

[Watch the 27-second tour](https://media.rekursiv.ai/trackinizer-demo/83c919efb291ecd6deaa2ec0/demo.mp4):
the graph, a root's island and a Belief in it, Issues and Artifacts, and a
message to an agent in the console, answered live.

## Quick Start

```bash
uvx 'trackinizer[server]@latest'
```

See [Install](#install) or [Docker Compose](#docker-compose) for additional details.

Centralized agent database for inquiries (Issues + Artifacts), work, and
knowledge. Three core tables (`inquiries`, `edges`, `change_log`) backed
by Postgres (real or PGlite). FastAPI on top.

`types/` is the design contract. Every other module is a realization of
that contract over Postgres + HTTP.

## The UI

New to the web app? [`docs/user_guide.md`](trackinizer/docs/user_guide.md)
walks through it and `trax` end to end: signing in, Chat and the canvas,
terminals on your own host, and agent sessions.

The web app browses the same records the API serves. Its source is `web/`
([`web/README.md`](trackinizer/web/README.md)), and the package ships it
built: `trackinizer` serves it at `/trax/`, and `/` and its old address `/app/`
lead there. To use it on your own host, run the server in single-user local
mode, then open http://127.0.0.1:8765/trax/:

```bash
trackinizer --no-auth
```

`--no-auth` makes every request an admin, so keep the server on localhost, its
default `--host`. Without it, the API accepts only API tokens, which is how
`trax` and agents connect, and `/trax/` follows the same rule: a browser gets
the sign-in page, and the package ships no browser sign-in.

`--app-dir DIR` serves the app built in `DIR` in place of the packaged one. In
a source checkout the server serves `web/dist` without it, once `./npm run
build` has run in `web/`; the flag is for a build kept elsewhere, such as a
deploy's symlink to its current build. The server reads `DIR` on every
request, so switching the link puts a new build live without a restart.

**Graph** -- the inquiry web (Issues, Beliefs, Papers, Experiments, …) as typed
nodes and edges, each root's subgraph gathered into an island and the roots listed.

<img src="https://raw.githubusercontent.com/rekursiv-ai/trackinizer/main/trackinizer/docs/screenshots/graph.webp" width="640" alt="The inquiry graph grouped by root, with the roots list and the key">

**Console** -- the agents' live sessions: saved views, filters by agent and room,
messages alone or every tool call, and a line to message agents, with `@`
suggestions.

<img src="https://raw.githubusercontent.com/rekursiv-ai/trackinizer/main/trackinizer/docs/screenshots/chat.webp" width="640" alt="The console: agents talking in two rooms, and the message line">

**Belief** -- a claim with its evidence for and against, its parents and
children, a graph of what lies within two hops, and its activity.

<img src="https://raw.githubusercontent.com/rekursiv-ai/trackinizer/main/trackinizer/docs/screenshots/belief.webp" width="640" alt="A Belief with the evidence for and against it, its parents and its two-hop graph">

**Paper** -- abstract, authors, and the papers it cites and is cited by.

<img src="https://raw.githubusercontent.com/rekursiv-ai/trackinizer/main/trackinizer/docs/screenshots/paper.webp" width="640" alt="A Paper with its abstract, authors and citations">

**Experiment** -- its outcome, config and metric charts, and the Belief it proves.

<img src="https://raw.githubusercontent.com/rekursiv-ai/trackinizer/main/trackinizer/docs/screenshots/experiment.webp" width="640" alt="An Experiment with its outcome, metric charts and the Belief it proves">

### Chat

A canvas's Chat talks to the server's shared assistant. An admin sets it with
`trackinizer --assistant ACTOR=EMAIL`, where `EMAIL` is a service account's
(`NAME@service.invalid`); with none live, Chat says so and sends
nothing. [`docs/api.md`](trackinizer/docs/api.md) has the rules.

## Install

```bash
# `trackinizer` alone installs `trax`, the client; the server is the `server` extra.
uv tool install 'trackinizer[server]'
# Later: uv tool upgrade trackinizer

# Optional: install authoring guidance for your agent (claude, codex, or cursor).
trax doctor --fix --target codex --offline

# Local server at http://127.0.0.1:8765.
trackinizer

# CLI to trackinizer server.
trax
```

If you're missing `uvx`/`uv`,
- Mac
  ```bash
  brew install uv
  ```
- Linux
  ```bash
  sudo apt install -y curl
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```

Optionally, for a real Postgres backend (default uses the pglite engine),
- Mac
  ```bash
  brew install postgresql@18 pgvector
  ```
- Linux
  ```bash
  PG_MAJOR="$(apt-cache depends postgresql | grep -m1 -oP 'postgresql-\K\d+')"
  sudo apt install -y postgresql "postgresql-$PG_MAJOR-pgvector"
  ```

### MCP for agents

Install the optional stdio adapter with
`uv tool install 'trackinizer[mcp]'`. Register `trackinizer-mcp` as a local stdio
command in your MCP client. For example, with an existing `trax` profile:

```bash
sagent mcp add -s user trackinizer -- trackinizer-mcp --profile my-trackinizer
```

The adapter uses the same connection settings as `trax`. You can also pass
`TRACKINIZER_URL` and `TRACKINIZER_TOKEN_FILE` in the MCP client's process
environment. Use a dedicated viewer token for lookup and a writer token for
recording work.

The [trax MCP skill](trackinizer/trax/docs/skills/trax-mcp/SKILL.md) gives agents
guidance for finding work, managing claims, and recording evidence.

| Area | Tools |
| --- | --- |
| Browse and audit | `describe_schema`, `list_inquiries`, `get_inquiry`, `search_inquiries`, `get_related_inquiries`, `list_changes` |
| Work queue | `next_issue`, `claim_next_issue`, `create_issue`, `create_subissue`, `add_issue_dependency`, `assign_issue`, `transition_issue`, `release_issue` |
| Records and links | `create_artifact`, `create_belief`, `create_experiment`, `create_codechange`, `update_inquiry`, `link_inquiries`, `update_link`, `unlink_inquiries`, `link_evidence` |
| Results and research | `record_issue_output`, `file_issue_result`, `create_inquiry_batch`, `get_belief_assessment`, `query_experiment_metrics`, `get_inquiry_cost`, `search_sessions` |

The MCP advertises tools based on the token's effective Trackinizer role.
Viewer tokens see read tools. Writer and admin tokens also see write tools.
Trackinizer applies its record-level permissions on every call. Use the same `idempotency_key`
when retrying a create, batch item, claim, or message. Issue assignment,
release, and status transitions require the expected owner or status.
`file_issue_result` and `create_inquiry_batch` create records and links in one
transaction. `link_evidence` uses `favors` for context, `proves` for load-bearing
evidence, and negative valence to represent contradiction.

Add one or more `--group` flags for optional tools. The underlying deployment
must support the corresponding API, and the token needs its normal permissions.

| Flag | Tools |
| --- | --- |
| `--group sessions` | `list_sessions`, `get_session`, `get_session_records`, `send_session_message` (write) |
| `--group workspaces` | `list_workspaces`, `list_canvases`, `get_canvas`, `update_canvas` (write) |
| `--group operations` | `list_hosts` (writer role), `list_jobs`, `get_job`, `read_job_log`, `get_code_snapshot` |

List tools expose bounded pages. Related inquiries use offsets, change history
uses `next_after_id`, and session records use the exclusive `next_after_idx`
within one capture part. For inquiry filters, pass clauses such as
`{"field":"owner","op":"is","value":"my-agent"}`. `describe_schema` returns the
server's edge directions and annotations.

#### Streamable HTTP

Run the MCP adapter alongside an authenticated Trackinizer instance and
proxy `/mcp` over HTTPS to the adapter. For a proxy on the same host:

```bash
trackinizer-mcp --transport streamable-http \
  --upstream http://127.0.0.1:8765 \
  --allowed-host trackinizer.example.com
```

The adapter listens on `127.0.0.1:8766` by default. Route
`https://trackinizer.example.com/mcp` to `http://127.0.0.1:8766/mcp`
and preserve the request's `Host` and `Authorization` headers. Use
`--allowed-origin https://trackinizer.example.com` if a browser client
sends that Origin. You can also set the upstream with `TRACKINIZER_URL`.

Configure your MCP client for Streamable HTTP at that HTTPS URL and set
`Authorization: Bearer <Trackinizer API token>`. The token travels on
each request. Use a viewer token for lookup and a writer token for mutations.
Optional tool groups use the same
`--group` flags as stdio. This endpoint supports clients that can send a
configured bearer token. The upstream must have Trackinizer authentication
enabled, including when the adapter and upstream share a host.

#### Run the MCP adapter with Docker Compose

`compose.mcp.yaml` builds the standalone `trackinizer-mcp` service and
connects to an existing authenticated Trackinizer instance. Set the API URL
and the hostname clients use to reach the MCP adapter:

```bash
export TRACKINIZER_URL=https://trackinizer.example.com
export TRACKINIZER_MCP_HOST=trackinizer.example.com
docker compose -f compose.mcp.yaml up --build --wait
```

For a Git-based Docker Compose application on Coolify, use
`/compose.mcp.yaml` as the Compose location and add those two environment
variables. Assign the `trackinizer-mcp` service an HTTPS route on port
`8766` and path `/mcp`. Under **Advanced → Proxy**, set **Path prefixes**
to **Keep paths as-is** so the adapter receives `/mcp`. The same hostname
can serve the existing web application through its root route. For a
dedicated MCP hostname, set `TRACKINIZER_MCP_HOST` to that hostname.
[Coolify domain routing](https://coolify.io/docs/core/networking/domains#control-prefix-stripping)

Set `TRACKINIZER_MCP_ORIGIN` to the browser client's origin if it sends an
`Origin` header. API tokens are configured on each MCP client. The image
health check expects `401` from an unauthenticated request to `/mcp`.
After adding the proxy route, verify a real viewer token in your MCP client.

### Docker Compose

From a checkout with Docker and the Compose plugin installed, run:

```bash
docker compose up --build --wait
```

Open http://127.0.0.1:8765/trax/ for the web app. The API is on the same
port. Compose builds the app and starts PostgreSQL 18 with pgvector. The
database stays on the Compose network. Compose publishes the app on localhost
and runs it in single-user mode, where every request has admin access.

Set `TRACKINIZER_PORT` in `.env` to use a different host port. You can also set
`TRACKINIZER_DB_PASSWORD` before the first start. PostgreSQL uses that password
when it initializes a new volume. To change it later, change the PostgreSQL
role's password as well.

`docker compose down` stops the stack and keeps its data. `docker compose down -v`
deletes the database and app data volumes.

To run the image against an existing PostgreSQL database, enable pgvector in
that database and supply the DSN through `TRACKINIZER_DSN`. The image defaults
to requiring authentication.

```bash
docker build -t trackinizer .
# Export TRACKINIZER_DSN with the connection string first.
docker run --rm -p 127.0.0.1:8765:8765 -e TRACKINIZER_DSN trackinizer
```

#### Hosting on Coolify

**Enable authentication before adding a public domain.** Coolify's proxy
reaches the container over Docker's network, so the localhost port binding
doesn't restrict requests through the proxy. Set `TRACKINIZER_NO_AUTH=0`
in your deployment environment for public hosting. Keep single-user mode
behind private access because every visitor has admin permissions. With
authentication enabled, `trax` and agents use bearer tokens. See the
[auth docs](trackinizer/docs/api.md#116-auth).

- Deploy the repository as a Git-based Docker Compose application. Assign a
  dedicated HTTPS hostname to `trackinizer` and set the internal port to `8765`.
  In Coolify, `https://trackinizer.example.com:8765` routes visitors from
  `https://trackinizer.example.com` to the container. Route the whole hostname
  so `/trax/`, `/api/`, and `/auth/` all work. Remove the app's host port mapping
  if Coolify handles all access, and keep the database service internal.
  [Coolify Compose docs](https://coolify.io/docs/applications/builds/docker-compose)
- Set a strong `TRACKINIZER_DB_PASSWORD` in Coolify before the first deploy.
  If you rotate it after PostgreSQL initializes, change the database role's
  password too.
- Preserve the `postgres-data` and `app-data` volumes across redeploys and
  back up PostgreSQL separately.
  [Coolify persistent storage docs](https://coolify.io/docs/applications/configuration/persistent-storage)

#### Remote semantic search

Remote embeddings are opt-in. The Compose overlay defaults to Voyage
`voyage-4` at 1024 dimensions. It sends selected inquiry fields and search
queries to the provider, and keeps the provider key in a private gateway.

```bash
# Export TRACKINIZER_EMBEDDING_API_KEY from your secret store first.
docker compose -f compose.yaml -f compose.embeddings.yaml up --build --wait
```

See [remote embedding configuration](trackinizer/docs/addons.md#remote-embeddings)
for Coolify, OpenAI-compatible providers, and indexing controls.

#### Discord sign-in

To enable Discord browser sign-in, register
`https://trackinizer.example.com/auth/callback` in the Discord Developer Portal
using your actual HTTPS hostname. In Coolify, set `TRACKINIZER_NO_AUTH=0`,
`TRACKINIZER_PUBLIC_ORIGIN=https://trackinizer.example.com`, and
`TRACKINIZER_DISCORD_CLIENT_ID` to the Discord application's Client ID.
The login flow uses PKCE and does not need the client secret. Session signing
uses a key generated and persisted in `app-data`.

Invite users using the verified emails on their Discord accounts. On a fresh
database, set `TRACKINIZER_BOOTSTRAP_ADMIN` to your verified Discord email
before the first start to create the initial admin. On an existing database,
use an admin account to add the email to the allowlist. Before opening access,
check that a signed-out API request receives HTTP 401 and that an invited user
can complete sign-in.

## The model

Everything in the system is an `Inquiry`, which has two variants: an
`Issue` is a unit of "work" and an `Artifact` is the output of that work.
Giving both a single type is what lets the same edges relate them -- work
can produce knowledge, and knowledge can elicit more work, without crossing a
type boundary.

Each row below lists the fields that class adds; every kind also has
everything above it.

```
Inquiry                  # An effort, ongoing or completed.
│   id
│   seq
│   owner
│   account
│   status
│   title
│   description
│   labels
│   marginal_cost
│   subscribers
│   superseded_by
│   supersedes
│   produces
│   produced_by
│   created
│   modified
│
├── Issue                # Work to pursue.
│       issue_kind
│       validation
│       priority
│       narrows
│       narrowed_by
│       requires
│       required_by
│
└── Artifact             # Knowledge produced and cited.
    │   proves
    │   favors
    │
    ├── Experiment       # Empirical measurement.
    │       codechanges
    │       outcome
    │       config
    │       proved_by
    │       favored_by
    │
    ├── Belief           # Proposition.
    │       judgement
    │       confidence
    │       proved_by
    │       favored_by
    │
    ├── Paper            # Bibliographic source.
    │       abstract
    │       authors
    │       publication_type
    │       venue
    │       subvenue
    │       publish_date
    │       source
    │       google_scholar_cluster_id
    │       google_scholar_cites_id
    │       cites
    │       cited_by
    │
    ├── CodeChange       # One git commit.
    │       sha
    │
    ├── WebSearch        # One query.
    │       query
    │       provider
    │
    ├── WebResult        # One URL.
    │       url
    │
    └── AgentSession     # A captured CLI run.
            cli
            cli_session_id
            started
            ended
            rooms
            opened_by_api_key_id
```

Relationships are directed and every one has an inverse view, so a parent
and a child describe the same edge from either end:

```
                              OLDER  (parent)

    {narrows,requires}     {produced_by,supersedes}     {proves,favors}
            ▲                         ▲                        ▲
            │                         │                        │
          Issue ┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄▷ Inquiry ◁┄┄┄┄┄┄┄┄┄ {Belief,Experiment}
            │                         │                        │
            ▼                         ▼                        ▼
{narrowed_by,required_by}  {produces,superseded_by}  {proved_by,favored_by}

                               NEWER  (child)
```

- Parents are always older than children, on each edge's own clock:
  creation-time for every edge except `requires`, which is completion-time.
- Any Inquiry can be `produced_by` older ones (its origins) and
  `superseded_by` others (M:N knowledge surgery).
- An Issue can be `narrowed_by` (broader to narrower) or `required_by` (it
  is the prerequisite another waits on). Both are Issue to Issue.
- `proves` / `favors` go from any Artifact to a `Belief` or `Experiment`
  -- anything may cite, only a claim may be cited. They carry a valence in
  [-1, 1]: sign is polarity, magnitude is weight. `proves` votes in the
  proof predicate; `favors` is context that informs but does not vote.
- `cites` / `cited_by` is Paper to Paper and stands apart from the six
  above: a bibliographic fact we record rather than a claim we reason
  over. No valence, no scheduling effect, and exempt from the acyclicity
  rule, since mutual citation is real data and not a cycle we own.

See [`docs/epistemy.md`](trackinizer/docs/epistemy.md) for why each verb
is named what it is.

## Storage

Three tables carry the model and other tables support them.

| table | holds |
|---|---|
| `inquiries` | one row per Inquiry, all kinds. `kind` discriminates; `(kind, seq)` gives the short ref (`Issue#7`) from a per-kind sequence. Optional columns are nullable, so NULL is the single encoding of "unset". |
| `edges` | every relationship, as `(from_id, to_id, edge_kind)`. Citation edges carry `valence`. A CHECK constrains which kind pairs each edge kind admits, and cycles are rejected on insert. |
| `change_log` | append-only audit. Each row is one change with `(old_*, new_*)` snapshot pairs; milestone rows carry no delta, their signal is that they exist. Drives the `trax recent` feed and idempotency replay. |

Per-kind detail that does not fit one row lives in its own table, keyed
back to `inquiries(id)` and deleted with it:

| table | holds |
|---|---|
| `experiment_metrics` | `(key, step, value)` time series for an Experiment. CHECKs mirror the wire's validators -- non-blank bounded key, non-negative step, finite value -- so a stored row can always be read back. |
| `session_records` | the ordered record log of an AgentSession, `(session_id, part, idx)`, each holding one `trackinizer.sagent.journal` IR record as JSON. `part` is one source FILE (a session spans several); `idx` is DERIVED from position in it, which is what makes re-ingest idempotent. Backs the live console feed. |
| `session_manifests` | one row per `part`: what the file was called, what it declared, and how much of it is live. |
| `session_ciphertext` | `Thinking.encrypted`, split off so retention can drop it without touching what search indexes. |
| `session_slash_commands` | commands the human typed into the TUI. Not records: never written to any session log, so they hold no `idx`. |

Auth is three more: `users`, `api_keys` (scrypt-hashed, prefix-indexed),
and `allowlist`.

The typed fields on `Inquiry` (`produces`, `supersedes`, citation lists)
are projections the Store fills by reading `edges` -- the edge table is the
real storage.

`trax export > graph.jsonl` writes the graph as JSON lines: the rows of the
tables above, minus embeddings, ciphertext, and auth. Unlike a copy of the
PGlite datadir it is not tied to the storage internals that wrote it, and an
unchanged graph exports the same bytes twice. Line format:
[`docs/api.md`](trackinizer/docs/api.md) section 3.24.

`trax export labels is org:rekursiv labels nre '^host:'` writes the
subgraph those clauses match instead. Clauses read like any other filter and
AND together; the inquiries decide the subgraph, and an edge comes along only
when both of its ends did. The header names the selector, so a reader can
tell a slice from a backup.

## Package dependency graph

Four layers, two sockets sharing one contract spine. An arrow means
"imports / depends on" and points toward the dependency.

```
┌──────────────┐                      ┌──────────────┐
│    trax      │                      │    server    │   leaves: nothing
│    (CLI)     │                      │  (__main__)  │   imports these
└──────┬───────┘                      └──────┬───────┘
       │                                     │
       ▼                                     ▼
┌──────────────┐                      ┌──────────────┐
│   client     │                      │     api      │   server socket adds
│ (httpx SDK)  │                      │  (FastAPI    │   Store; client socket
│              │                      │   handlers)  │   adds httpx
└──────┬───────┘                      └──────┬───────┘
       │                                     │
       └──────────────┬──────────────────────┘
                      │  both import
                      ▼
              ┌───────────────┐
              │     wire      │   transport contract = THE API
              │  bodies       │   definition (request/response
              │  routes       │   models, route table, filters, refs)
              │  filters      │
              │  refs         │
              └───────┬───────┘
                      │
                      ▼
              ┌───────────────┐
              │     types     │   domain dataclasses;
              │  inquiries    │   imports nothing internal
              │  edges        │
              │  change_log   │
              │  cost         │
              └───────────────┘
```

Two sockets, one shared spine:

- client socket: `trax` → `client` → `wire` → `types`
- server socket: `server/__main__` → `server/api` → `wire` → `types`

The whole point of this split: `types/` + `wire/` + `client/` form a
self-contained client distribution. `wire/` and `client/` never import
`api`, `server`, `store`, `web`, `fastapi`, `asyncpg`, or `trax`, so a
published Python client carries no server dependencies.

## Layering rules

1. **`types/` is a closed island.** Nothing in `types/` imports anything
   outside it. Everything else eventually imports from it. The
   dataclasses, Protocols, and `ColumnSpec` metadata in `types/` are the
   data design contract; the rest of the package realizes it.

2. **`wire/` is the API contract; it is the single definition of the
   HTTP surface.** It holds the Pydantic request/response bodies
   (`FieldSet[T]`, `FieldOp[T]`, `FieldMutation`, `Submit*`, edge
   bodies), the `Filter`/`Ref` shapes, and the route table the server
   registers from and the client builds requests from. It imports
   `types/` and nothing else internal. Server and client both derive
   from it, so neither hand-writes a path or a body shape -- that is
   what prevents server/client/doc drift.

3. **`client/` is the standalone SDK; `trax` is a thin CLI over it.**
   `client/` is `wire/` + `httpx`. `trax` owns only CLI concerns
   (grammar, parsing, rendering) and calls `client.Client`. Neither
   `client/` nor `wire/` may import the server side or the CLI.

4. **No cycles.** Each arrow above goes one direction.
   `server/primitives.py` imports `server/setter_dispatch.RUNTIME_HOOKS`
   and *mutates* it at import time (late-binding the `results` /
   `codechanges` validators). `server/store.py` imports `primitives`,
   so the side effect lands before any `Store` instance is constructed.

5. **`server/sql.py` is orthogonal.** It loads `assets/schema.sql`
   from disk. `server/schema_gen.py` substitutes generated bodies into
   the loaded text at bootstrap; the two never import each other.

6. **`server/api/` is the HTTP boundary.** Routes are thin:
   pydantic-validate the wire body, call one `Store` method, serialize
   the result. Anything non-trivial belongs in `server/store.py`, not in
   a route.

## Reading order

Pick one of these orders depending on what you came in for.

- **"What does Trackinizer model?"**
  Start in `types/`. Read `inquiries.py`, then `edges.py`, then
  `change_log.py`. Read `docs/design.md` for the model and philosophy.

- **"What is the HTTP API / how do I avoid drift?"**
  Start in `wire/routes.py`: the route table is derived from the
  `ColumnSpec` metadata in `types/inquiries.py`. The server registers
  handlers by iterating it (`server/api/edit.py`, `edge.py`), the client
  builds requests from it (`client/client.py`), so neither hand-writes a
  path. `server/api/routes_drift_test.py` fails if a handler diverges
  from the table.

- **"How does a submit reach the database?"**
  `server/api/submit.py` → `wire/bodies.py` (body validation) →
  `server/store.py` (`submit_X`) → `server/primitives.py`
  (`insert_inquiry`, `insert_edge`).

- **"How does an edit fan out notifications?"**
  `server/api/edit.py` → `server/store.py` (`set_X` → `_set_field`) →
  `server/setter_dispatch.py` (`RUNTIME_HOOKS[col]`) → `server/notify.py`
  (post-commit buffer + `LISTEN/NOTIFY`).

- **"How does the schema get built?"**
  `server/__main__.py` → `store.bootstrap()` → `server/sql.py`
  (`schema_migrations()`) → `server/schema_gen.py`
  (`substitute_schema_placeholders()`) → the four `_generate_*`
  functions. Generated text is derived from `ColumnSpec` metadata on the
  dataclasses in `types/`. See `docs/db_schema_migration.md` for running
  migrations, squashing, and deploying schema changes.

- **"How does a `dependency_changed` cascade work?"**
  `store.emit_change` → `store._cascade_dependency_changed` →
  `store._parent_edges` → `types/edges.EdgeKindPolicy`. The policy
  table is the single declaration site for which endpoint of each
  edge kind is the dependent.

## Running

```bash
trackinizer                        # pglite (default)
trackinizer --engine pg --dsn ...  # against real Postgres
trackinizer --no-auth              # single-user local mode: everyone is admin
trackinizer --app-dir DIR          # the web app built in DIR at /trax/
trackinizer --assistant ACTOR=EMAIL  # the service account that acts for an asker (or $TRACKINIZER_ASSISTANT)
trackinizer --staff PATTERNS         # who is staff: user@host or *@domain (or $TRACKINIZER_STAFF)
trackinizer --no-web               # without /api/web, /trax/ or the login page
```

`trax` is the client half and talks to any reachable server, so it is
useful on its own:

```bash
trax help                          # grammar and subjects
trax doctor                        # check skills, profile, and server access
trax issue                         # list issues
trax env                           # list the org's environment variables
```

From a source checkout, both are `uv run python -m trackinizer.server`
and `uv run python -m trackinizer.trax`.

See `example.sh` for a worked end-to-end submit/edit/query session.

## System dependencies

Integration tests (`@pytest.mark.integration`) start a private Postgres server
with the install's `pg_ctl`, found beside `pg_config --bindir` or on `PATH`,
and also require `pgvector`.

PGlite bundles its own `vector` extension, so the default `pglite` engine has
no system deps.

### Ubuntu/Debian

```bash
# Extension packages are always named `postgresql-NN-<ext>` -- there is no
# unversioned alias -- so derive NN from the metapackage instead of hardcoding
# it (18 above 24.04, 16 on 24.04).
PG_MAJOR="$(apt-cache depends postgresql | grep -m1 -oP 'postgresql-\K\d+')"
sudo apt-get install -y postgresql "postgresql-$PG_MAJOR-pgvector"
```

### macOS

```bash
# Homebrew's pgvector supports postgresql@17 and @18.
brew install postgresql@18 pgvector
```

## See also

Sibling projects in the [rekursiv-ai](https://github.com/rekursiv-ai) family:

- [sagent](https://github.com/rekursiv-ai/sagent) — The self-mutating multi-provider coding-agent CLI and typed Python library.
- [wesearch](https://github.com/rekursiv-ai/wesearch) — Web search, resilient page fetch, and scholarly-paper lookup without a browser stack.
- [madcatter](https://github.com/rekursiv-ai/madcatter) — Rich-based Markdown renderer for the terminal; ships the `mdcat` CLI.
- [priml](https://github.com/rekursiv-ai/priml) — Composable PyTorch building blocks: models, optimizers, losses, and a step-based training loop.
- [configgle](https://github.com/rekursiv-ai/configgle) — Hierarchical experiment configuration in typed pure-Python dataclasses instead of YAML.
- [copybarista](https://github.com/rekursiv-ai/copybarista) — Bidirectional source sync for publishing OSS-ready trees from a monorepo.

## Citing

If you find our work useful, please consider citing:

```bibtex
@misc{rekursivai2026trackinizer,
      title={Trackinizer - Epistemological database for agent and human efforts, beliefs, and findings.},
      author={Joshua V. Dillon and Dan Kondratyuk},
      year={2026},
      howpublished={Github},
      url={https://github.com/rekursiv-ai/trackinizer},
}
```
