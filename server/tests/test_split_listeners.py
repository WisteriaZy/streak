from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx

from app.api import create_app
from app.config import Settings

SYNC_TOKEN = "test-sync-token-123"
MCP_TOKEN = "test-mcp-token-456"


def make_settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        sync_token=SYNC_TOKEN,
        mcp_token=MCP_TOKEN,
        port=8016,
        mcp_port=8017,
        backup_keep_days=14,
        sse_heartbeat_seconds=0.15,
        server_device_id="server-test",
    )


@asynccontextmanager
async def open_client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


def _mcp_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {MCP_TOKEN}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }


def _parse_mcp(response: httpx.Response) -> dict[str, Any]:
    body = response.text
    if body.lstrip().startswith("{"):
        return json.loads(body)
    for line in body.splitlines():
        if line.startswith("data: "):
            return json.loads(line[len("data: ") :])
    raise AssertionError(f"unexpected MCP payload: {body[:200]!r}")


def test_public_app_does_not_mount_mcp(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path), include_mcp=False)

    async def scenario() -> None:
        assert app.state.mcp is None
        async with open_client(app) as client:
            listed = await client.post(
                "/mcp/",
                headers=_mcp_headers(),
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            )
            assert listed.status_code == 404, listed.text
            assert (await client.get("/mcp")).status_code == 404
            health = await client.get("/healthz")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"

    asyncio.run(scenario())


def test_public_app_still_serves_sync(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path), include_mcp=False)

    async def scenario() -> None:
        async with open_client(app) as client:
            unauth = await client.post("/api/v1/sync", json={"payload": {}})
            assert unauth.status_code == 401
            ok = await client.post(
                "/api/v1/sync",
                headers={"Authorization": f"Bearer {SYNC_TOKEN}"},
                json={"payload": {}},
            )
            assert ok.status_code == 200, ok.text
            assert "revision" in ok.json()

    asyncio.run(scenario())


def test_internal_app_serves_mcp_with_shared_state(tmp_path: Path) -> None:
    public_app = create_app(make_settings(tmp_path), include_mcp=False)
    state = public_app.state
    internal_app = create_app(
        make_settings(tmp_path),
        include_mcp=True,
        db=state.db,
        engine=state.engine,
        broadcaster=state.broadcaster,
    )

    async def scenario() -> None:
        assert internal_app.state.db is state.db
        assert internal_app.state.engine is state.engine
        assert internal_app.state.mcp is not None
        async with internal_app.state.mcp.session_manager.run():
            async with open_client(internal_app) as client:
                unauth = await client.post(
                    "/mcp/",
                    headers={"Accept": "application/json, text/event-stream"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                )
                assert unauth.status_code == 401
                await client.post(
                    "/mcp/",
                    headers=_mcp_headers(),
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "pytest", "version": "1.0"},
                        },
                    },
                )
                listed = _parse_mcp(
                    await client.post(
                        "/mcp/",
                        headers=_mcp_headers(),
                        json={"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
                    )
                )
                names = {tool["name"] for tool in listed["result"]["tools"]}
                assert {"get_today_overview", "list_todos"} <= names

    asyncio.run(scenario())
