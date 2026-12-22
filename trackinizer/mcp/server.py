#!/bin/sh
# ruff: noqa: EXE003, D300, D205 -- Polyglot shell/Python script.
# fmt: off
'''' 2>/dev/null #
exec uv --quiet --project "$(dirname "$0")" run --frozen --no-sync python3 -P "$0" "$@"
Serve Trackinizer tools over stdio or authenticated Streamable HTTP.
'''
# fmt: on

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, cast

import argparse
import os
import sys

from trackinizer.client.errors import ClientError
from trackinizer.mcp.common import key_can_write
from trackinizer.mcp.tools import make_server
from trackinizer.trax.client_cache import close_clients
from trackinizer.trax.connection import connect


if TYPE_CHECKING:
    from trackinizer.mcp.groups import ToolGroup


def main() -> int:
    """Run Trackinizer MCP on the selected transport.

    Returns:
      status: Zero on normal shutdown or two for client and installation errors.

    """
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n", 2)[2] if __doc__ else None,
    )
    _add_arguments(parser)
    namespace = parser.parse_args()
    args = cast(_Args, namespace)
    try:
        if args.transport == "streamable-http":
            if args.profile is not None:
                parser.error(
                    "--profile applies to stdio. Use --upstream for Streamable HTTP.",
                )
            if args.upstream is None or args.upstream == "":
                parser.error("Streamable HTTP requires --upstream or TRACKINIZER_URL.")
            from trackinizer.mcp.http import serve_http  # noqa: PLC0415 -- HTTP transport is optional.

            serve_http(
                args.upstream,
                host=args.listen_host,
                port=args.listen_port,
                allowed_hosts=args.allowed_host,
                allowed_origins=args.allowed_origin,
                groups=tuple(args.group),
            )
            return 0
        client = connect(namespace)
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


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--profile", help="Use a named trax profile.")
    # Older clients may pass this flag. It grants no access.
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
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
    )
    http.add_argument(
        "--host",
        dest="listen_host",
        default="127.0.0.1",
        help="Local listen address.",
    )
    http.add_argument(
        "--port",
        dest="listen_port",
        type=int,
        default=8766,
        help="Local listen port.",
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


class _Args(Protocol):
    profile: str | None
    transport: str
    upstream: str | None
    listen_host: str
    listen_port: int
    allowed_host: list[str]
    allowed_origin: list[str]
    group: list[ToolGroup]


if __name__ == "__main__":
    raise SystemExit(main())
# vim: ft=python
