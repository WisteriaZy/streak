"""Run the public sync listener and the internal MCP listener side by side.

The cloud sync surface (``/api/v1/*``) is what the Flutter clients reach through
the Cloudflare tunnel, so it stays on the public port. The MCP surface is only
consumed by the Personal AI Hub on the same host, so it gets its own port and
its own app instance that has no sync routes mounted at all. Both apps share one
``Database``/``SyncEngine`` instance, so there is still a single SQLite writer
lock in a single process.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal

import uvicorn

from app.api import create_app
from app.config import Settings
from app.digest import DigestScheduler


def _build_server(app: object, host: str, port: int) -> uvicorn.Server:
    server = uvicorn.Server(
        uvicorn.Config(app, host=host, port=port, log_level="info", access_log=True)
    )
    # Both servers live in one event loop, so the outer coroutine owns signals.
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    return server


async def _run() -> None:
    cfg = Settings.from_env()
    public_app = create_app(cfg, include_mcp=False)
    state = public_app.state
    internal_app = create_app(
        cfg,
        include_mcp=True,
        db=state.db,
        engine=state.engine,
        broadcaster=state.broadcaster,
    )

    digest_task = asyncio.create_task(
        DigestScheduler(cfg, state.db, state.engine).run_forever(),
        name="streak-digest",
    )

    servers = [
        _build_server(public_app, cfg.sync_host, cfg.port),
        _build_server(internal_app, cfg.mcp_host, cfg.mcp_port),
    ]

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _request_stop(*_args: object) -> None:
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(sig, _request_stop)

    tasks = [
        asyncio.create_task(server.serve(), name=f"uvicorn-{server.config.port}")
        for server in servers
    ]
    stop_task = asyncio.create_task(stop.wait(), name="streak-stop-waiter")

    try:
        await asyncio.wait([*tasks, stop_task], return_when=asyncio.FIRST_COMPLETED)
    finally:
        digest_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await digest_task
        stop_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stop_task
        for server in servers:
            server.should_exit = True
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task


def main() -> None:
    asyncio.run(_run())


if __name__ == "__main__":
    main()
