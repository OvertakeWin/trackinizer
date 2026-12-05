# Addons

An addon is an application built on the trax graph: a sweep that keeps derived
data current, a chat bot that files what it hears, an embedding service. Visual
modules (see [visual_modules.md](visual_modules.md)) choose how the browser
shows the graph; addons are everything that runs behind it.

The server does not know any addon by name. A **deployment** is a configgle
config holding everything one site runs: its visual catalog and its addons. The
same deployment drives the server and the standalone runner. Leaving an addon
out of a deployment switches it off everywhere: in production, a site that must
not load an embedding model simply does not list it.

## One rule about state

Durable state lives only in trackinizer, in the database. An addon keeps only
caches: things it can rebuild from the graph and lose on a restart without
losing anything. An addon that needs to remember something writes a row; it does
not write a file or a note in memory that matters after a crash. That is what
lets any addon restart, move host, or run twice while another copy is down.

A table of an addon's own, built by its `migrations` in a Postgres schema of its
own, holds only such a cache, indexed for a query the graph's rows cannot serve:
the embedding addon's `embedding.vectors`, which its sweep rebuilds from the text
it embeds. Each table needs a `Justification` in
`server/private/new_tables_test.py`.

## The contract

`addons/addon.py` defines it. An addon is a trusted class with a nested
`Config(Fig[...])`. Its `manifest()` returns an `AddonManifest`, which names the
parts it contributes and where each one runs:

| Part | Runs | Gets |
|---|---|---|
| `server_services` | as tasks inside the trackinizer server | `ServerContext`: the server's `Store` and live-session inbound queue |
| `standalone_services` | in their own process, started by the runner | `StandaloneContext`: a trax HTTP client from the process's trax profile |
| `routers` | mounted by the server under `/api/addons/<name>` | FastAPI routers; every route requires at least `viewer` |

A manifest has no name. An addon's name is its field name in the deployment
config, so one addon class can run twice under two names.

A service has a `name`, a one-sentence `description`, and `async run(context)`.
It serves until cancelled. If it raises, the error is logged and the service
restarts after a delay that doubles up to a minute. If it returns, it has
finished and is not restarted. A failing addon never takes the API down.

Routers are HTTP-only. A router that holds a WebSocket route, however deeply
included, makes the deployment fail to build with an error naming the addon and
the route. The catalog lists the routes of included sub-routers too.

Choose the placement by trust, not convenience:

- A **server service** shares the API's process, its database pool and its
  event loop. It must not block the loop or hold third-party credentials.
  Use it for derived data the graph owns, such as a sweep over `change_log`.
- A **standalone service** runs as its own user with its own credentials, and
  reaches trax only through the HTTP API with a profile token. Use it for
  anything that talks to the outside world, spawns agents, or needs a GPU.

Building a deployment constructs every addon and calls its `manifest()`, in the
server as well as in the runner, including for an addon that has only standalone
services. Both must stay cheap: no connections and no secret reads. Build
connections in `run()`.

## Deployments

`addons/deployment.py` composes a site:

```python
from dataclasses import field

from configgle import Makes
from trackinizer.addons.deployment import Deployment


class Production(Makes["Deployment"], Deployment.Config):
    chat: ChatBridge.Config = field(default_factory=ChatBridge.Config)
    """The chat bridge."""

    lineage: LineageSweep.Config | None = field(default_factory=LineageSweep.Config)
    """The lineage sweep; ``None`` switches it off."""


def production() -> Production:
    cfg = Production()
    cfg.chat.model = "small"
    return cfg
```

`Deployment.Config` itself holds only `visuals`, the visual catalog config
(`Canvas.Config`). A site subclasses it and adds one field per addon, typed
with that addon's own config, so a factory sets addon fields with full type
checking. The field name is the addon's name: it appears in
`/api/addons/<name>` and in `--addon <name>`. A field that is `None` is
switched off; any other field must hold an addon config, or building the
deployment fails naming the field. The factory is a zero-argument function,
resolved by dotted path.

Start the server with it. Its server services start after the store
bootstraps, its routes are mounted before the first request, and its visuals
become the catalog the visual routes serve:

```sh
python -m trackinizer.server --addons mysite.deployments.production
# or TRACKINIZER_ADDONS=mysite.deployments.production
```

`GET /api/addons` lists what the deployment runs, services by placement and
mounted routes, without touching any service.

Run an addon's standalone services, and inspect a deployment before shipping
it:

```sh
python -m trackinizer.addons run mysite.deployments.production --addon chat
python -m trackinizer.addons show mysite.deployments.production
```

`show` prints the finalized config (`pprint(hide_default_values=False)`) and
the catalog. `--override PATH=VALUE` edits the deployment config on both
commands, and `--addon-override` does the same on the server. A path reaches an
addon's fields through its name, and the visuals through `visuals`; `NAME=null`
switches an optional addon off:

```sh
python -m trackinizer.addons run mysite.deployments.production \
    --addon chat --override chat.model=small
python -m trackinizer.server --addons mysite.deployments.production \
    --addon-override visuals.default_visual=mysite.board
```

A bad factory path, a bad override, or an unknown `--addon` exits with a
message and a nonzero status, not a traceback.

## Secrets and configuration

A config holds values that can be printed, diffed and shared, never a secret.
When a service needs a credential, its config names the environment variable
that holds it, and the service reads it in `run()`. Under systemd, that
variable comes from the unit's `EnvironmentFile`.

Inject capabilities rather than enumerating them. A slot typed
`Makeable[SomeProtocol]` lets a test or a local run swap in a fake: a fake
Slack server, or a stub embedder. A `Literal` naming the implementations would
not.

Browser and agent input never reaches configgle's `deserialize()` or a factory
path. Only the operator, through flags, unit files or the runner's arguments,
chooses a deployment.

## Remote embeddings

The packaged `trackinizer.addons.embedding.remote_deployment.remote_embeddings`
factory enables semantic search with the standard `trackinizer[server]` image
or install. The local Qwen backend is still the default for a site that builds
`EmbeddingAddon.Config()` and uses the `embedding` extra.

Enable the remote factory only if your site's data policy permits transmitting
text to the embedding provider. The sweep sends titles and descriptions of
Issues and Beliefs, plus titles and abstracts of Papers, including historical
and access-restricted inquiries. Session transcripts and edge notes are off by
default. Fused or vector searches send the search query. Keyword-only searches
stay local. Trackinizer continues to apply its access policy before ranking
results. The provider sees configured text regardless of which Trackinizer
users can read it.

### Voyage and Docker Compose

The default provider sends `document` or `query` input to the [native Voyage
embeddings API](https://docs.voyageai.com/reference/embeddings-api), requesting
`voyage-4` with `output_dimension=1024`. Set
`TRACKINIZER_EMBEDDING_API_KEY` as a runtime secret, then run:

```sh
docker compose -f compose.yaml -f compose.embeddings.yaml up --build --wait
```

The overlay adds an internal `embedding-gateway` that forwards only
`POST /embeddings` to the configured upstream URL. It injects the provider
key and discards provider error bodies. Only the gateway receives the key.
The API server uses the private relay without credentials and does not need
network access to the provider. Keep the gateway on dedicated Compose networks
with no public domain, published port, or untrusted peers. For a credential-free
provider, set `TRACKINIZER_EMBEDDING_KEY_ENV` to an explicitly empty value.

### Coolify

In the Git repository used by your Coolify Docker Compose application, merge
the service and network definitions from `compose.embeddings.yaml` into the
deployment's Compose file. Keep its existing authentication, volumes and
Trackinizer domain settings. Give the gateway no domain or port mapping.
Set `TRACKINIZER_EMBEDDING_API_KEY` as a runtime-only secret in Coolify. Only
the gateway's service definition should map it into a container. The gateway
needs outbound access to the provider over HTTPS. If you run the MCP adapter
separately, configure embeddings on the Trackinizer API app that owns the
database.

### API and indexing settings

| Variable | Purpose |
| --- | --- |
| `TRACKINIZER_ADDONS` | Set to `trackinizer.addons.embedding.remote_deployment.remote_embeddings` to opt in. The Compose overlay sets it. |
| `TRACKINIZER_EMBEDDING_PROVIDER` | `voyage` (default) or `openai` for an OpenAI-compatible endpoint. |
| `TRACKINIZER_EMBEDDING_ENDPOINT` | Full provider URL ending in `/embeddings`. Defaults to the provider's public API. Set the same value on the API server and gateway. URLs must be free of credentials and query strings. |
| `TRACKINIZER_EMBEDDING_MODEL` | Provider model name. Defaults to `voyage-4` for Voyage. Required for OpenAI-compatible providers. |
| `TRACKINIZER_EMBEDDING_REVISION` | Operator-controlled identity for the deployed weights or provider revision. Defaults to `voyage-4` for the default public Voyage model. Required for custom models or endpoints. Change it when the endpoint begins emitting incompatible vectors under the same model name. |
| `TRACKINIZER_EMBEDDING_DIM` | Expected vector width, default `1024`. Set it to the actual output width, including when omitting the OpenAI dimensions field. |
| `TRACKINIZER_EMBEDDING_SEND_DIMENSIONS` | Set to `1` to include the optional `dimensions` field for an OpenAI-compatible provider that supports it. Voyage always sends `output_dimension`. |
| `TRACKINIZER_EMBEDDING_GATEWAY_URL` | Private relay URL, set by the overlay. Leave unset for a direct credential-free endpoint. |
| `TRACKINIZER_EMBEDDING_KEY_ENV` | Gateway only. Name of the environment variable holding the credential. Defaults to `TRACKINIZER_EMBEDDING_API_KEY`. An explicitly empty value disables the Authorization header. |

For example, set the provider to `openai`, the endpoint to
`https://embeddings.example.com/v1/embeddings`, the model to your deployment's
model name, the revision to its weight or release identifier, and the width to
its actual output dimension. The endpoint must return indexed float arrays.

Customize the packaged factory with `--addon-override PATH=VALUE` or use a site
factory of your own. To use overrides in Compose, keep `--engine pg` in the
server command and append the flags. Each indexing surface can be controlled
independently:

```sh
--addon-override 'embedding.session_kinds=["UserMessage"]'
--addon-override 'embedding.edge_notes=true'
--addon-override 'embedding.inquiry_fields={"Issue":["title","description"]}'
```

The first two examples **enable additional outbound text**. Use an empty list
or `false` to keep the respective surface off. An empty inquiry field map
disables inquiry text indexing independently of notes and transcripts.

The `embedding.model` options include `document_prefix`, `query_prefix`,
`batch_size` (default 32), `timeout_sec` (default 5 per attempt), `retries`
(default 1), and `retry_delay_sec` (default 0.25). Queries and documents use
the same model by default. To use distinct, verified compatible models,
set `query_model`, `query_revision` and `compatible_space` together.
Matching dimensions alone do not establish compatibility. Stored vectors are
keyed by both model identities, preprocessing, width and indexing settings.
Changing those settings rebuilds the index without searching incompatible rows.

The sweep checks the provider on startup, backfills existing records, applies
edits, and retries after failures. Fused search falls back to keyword results
with `semantic: false` and `degraded: true` when query inference is unavailable.
It tries the vector arm again on subsequent searches. Indexing remains
eventually consistent while the sweep catches up after downtime.
