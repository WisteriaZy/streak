from __future__ import annotations

import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.config import Settings
from app.db import Database
from app.events import EventBroadcaster
from app.mcp_server import create_mcp_server
from app.merge import SyncEngine, utc_iso


class SyncRequest(BaseModel):
    knownRevision: int | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


def _extract_bearer(authorization: str | None) -> str:
    if not authorization:
        return ""
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return ""
    return parts[1].strip()


def _verify_token(provided: str, expected: str) -> bool:
    if not expected:
        return False
    return secrets.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


class BearerAuthASGI:
    """ASGI wrapper enforcing Bearer token auth for mounted sub-apps such as /mcp."""

    def __init__(self, app: Any, expected_token: str, realm: str = "mcp") -> None:
        self.app = app
        self.expected_token = expected_token
        self.realm = realm

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            headers = {
                k.decode("latin1").lower(): v.decode("latin1")
                for k, v in scope.get("headers", [])
            }
            token = _extract_bearer(headers.get("authorization"))
            if not _verify_token(token, self.expected_token):
                res = JSONResponse(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    content={"detail": f"Invalid or missing {self.realm} bearer token"},
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await res(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(
    settings: Settings | None = None,
    *,
    include_mcp: bool = True,
    db: Database | None = None,
    engine: SyncEngine | None = None,
    broadcaster: EventBroadcaster | None = None,
) -> FastAPI:
    """Build the server app.

    ``include_mcp=False`` yields the public app: it serves cloud sync only and has
    no ``/mcp`` mount at all, so the MCP surface can be bound to a separate
    loopback/internal listener instead of being reachable through the tunnel.
    Passing existing ``db``/``engine``/``broadcaster`` lets both apps share one
    SQLite connection pool and write lock inside a single process.
    """
    cfg = settings or Settings.from_env()
    db = db if db is not None else Database(cfg)
    engine = engine if engine is not None else SyncEngine(db)
    broadcaster = broadcaster if broadcaster is not None else EventBroadcaster()
    mcp = create_mcp_server(engine, broadcaster) if include_mcp else None
    mcp_http = mcp.streamable_http_app() if mcp is not None else None

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if mcp is None:
            yield
            return
        async with mcp.session_manager.run():
            yield

    app = FastAPI(
        title="Streak Sync & MCP Server" if include_mcp else "Streak Sync Server",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.db = db
    app.state.engine = engine
    app.state.broadcaster = broadcaster
    app.state.mcp = mcp

    def require_sync_auth(
        authorization: str | None = Header(default=None),
    ) -> None:
        token = _extract_bearer(authorization)
        if not _verify_token(token, cfg.sync_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing sync bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            )

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {
            "status": "ok",
            "revision": db.get_revision(),
            "serverTime": utc_iso(),
        }

    @app.post("/api/v1/sync", dependencies=[Depends(require_sync_auth)])
    async def sync_endpoint(body: SyncRequest) -> dict[str, Any]:
        result = engine.merge_payload(body.payload)
        snapshot: dict[str, Any] | None = None
        if result.changed:
            broadcaster.publish(revision=result.revision, source="sync")
            snapshot = engine.export_snapshot()
            db.write_json_backup(snapshot)
        elif body.knownRevision != result.revision:
            snapshot = engine.export_snapshot()

        resp: dict[str, Any] = {
            "revision": result.revision,
            "serverTime": result.server_time,
            "changed": result.changed,
        }
        if snapshot is not None:
            resp["snapshot"] = snapshot
        return resp

    @app.get("/api/v1/events", dependencies=[Depends(require_sync_auth)])
    async def events_endpoint(request: Request) -> StreamingResponse:
        queue = broadcaster.subscribe()

        async def stream() -> AsyncIterator[str]:
            try:
                initial = {
                    "revision": db.get_revision(),
                    "source": "hello",
                    "ts": 0,
                }
                yield f"event: sync\ndata: {json.dumps(initial)}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event = await asyncio.wait_for(
                            queue.get(), timeout=cfg.sse_heartbeat_seconds
                        )
                        yield f"event: sync\ndata: {json.dumps(event.to_dict())}\n\n"
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
            finally:
                broadcaster.unsubscribe(queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/v1/backup/export", dependencies=[Depends(require_sync_auth)])
    async def export_backup() -> dict[str, Any]:
        return engine.export_snapshot()

    if mcp_http is not None:
        app.mount("/mcp", BearerAuthASGI(mcp_http, cfg.mcp_token, realm="mcp"))
    return app


app = create_app()
