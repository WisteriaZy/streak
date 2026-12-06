from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from app.api import create_app
from app.config import Settings
from app.merge import FORGET_AFTER_MS

SYNC_TOKEN = "test-sync-token-123"
MCP_TOKEN = "test-mcp-token-456"


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        sync_token=SYNC_TOKEN,
        mcp_token=MCP_TOKEN,
        port=8016,
        backup_keep_days=14,
        sse_heartbeat_seconds=0.15,
        server_device_id="server-test",
    )


@pytest.fixture()
def app(settings: Settings):
    return create_app(settings)


@asynccontextmanager
async def open_client(app):
    async with app.state.mcp.session_manager.run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac


def sync_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {SYNC_TOKEN}"}


def mcp_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {MCP_TOKEN}",
        "Accept": "application/json, text/event-stream",
    }


def _habit(habit_id: str, name: str, completions: dict | None = None, **extra) -> dict:
    base = {
        "id": habit_id,
        "name": name,
        "icon": "target",
        "category": "",
        "description": "",
        "color": 0xFF7C5CFC,
        "order": 0,
        "numberOfCompletionsPerDay": 1,
        "completions": completions or {},
        "interval": 0,
        "targetFrequency": 1,
        "scheduleWeekdays": [],
        "scheduleEvery": 2,
        "scheduleUnit": 0,
        "reminders": [],
        "coverPath": "",
        "coverClarity": 100,
        "createdAt": "2026-03-01T08:00:00Z",
        "kind": 0,
        "dailyCost": 0,
        "unitLabel": "",
        "incrementAmount": 1,
        "quantKind": 0,
        "bookCoverPath": "",
        "soundUri": "",
        "soundName": "",
        "focusMinutes": 25,
        "focusBreakMinutes": 0,
        "focusOnly": False,
        "tracking": False,
        "anyAmount": False,
        "anySteps": False,
        "stepsNeeded": 0,
        "difficulty": 0,
        "startMinute": -1,
        "durationMinutes": 0,
        "substeps": [],
        "vacations": [],
        "missReasons": {},
    }
    base.update(extra)
    return base


def _todo(todo_id: str, text: str, done: bool = False, **extra) -> dict:
    base = {
        "id": todo_id,
        "text": text,
        "done": done,
        "date": "05-03-2026",
        "minutes": None,
        "estimate": None,
        "priority": 1,
        "photos": [],
        "tags": [],
        "project": "",
        "steps": [],
        "paper": -1,
        "cover": "",
        "pinned": False,
        "createdAt": "2026-03-01T08:00:00Z",
        "doneAt": None,
    }
    base.update(extra)
    return base


async def test_healthz_and_auth_isolation(app):
    async with open_client(app) as client:
        r = await client.get("/healthz")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        r_no_auth = await client.post("/api/v1/sync", json={"payload": {}})
        assert r_no_auth.status_code == 401

        r_wrong = await client.post(
            "/api/v1/sync",
            headers={"Authorization": f"Bearer {MCP_TOKEN}"},
            json={"payload": {}},
        )
        assert r_wrong.status_code == 401

        r_mcp_wrong = await client.post(
            "/mcp/",
            headers={"Authorization": f"Bearer {SYNC_TOKEN}"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
        assert r_mcp_wrong.status_code == 401


async def test_sync_lww_per_day_tombstones_and_room_merge(app, settings: Settings):
    async with open_client(app) as client:
        now = int(time.time() * 1000)
        h1 = _habit(
            "h-run",
            "Morning Run",
            completions={
                "01-03-2026": {"date": "01-03-2026", "numberOfCompletions": 1},
                "02-03-2026": {"date": "02-03-2026", "numberOfCompletions": 1},
            },
        )
        t1 = _todo("t-1", "Buy coffee", done=False)
        t2 = _todo("t-del", "Obsolete task", done=False)

        payload_a = {
            "app": "streak",
            "version": 2,
            "device": "dev-a",
            "changes": {"h-run": now - 5000, "t-1": now - 5000, "t-del": now - 5000},
            "deleted": {},
            "cleared": {},
            "days": {
                "h-run|01-03-2026": now - 5000,
                "h-run|02-03-2026": now - 5000,
            },
            "habits": [h1],
            "todos": [t1, t2],
            "settings": {
                "roomOwned": {"rug_olive": 1},
                "roomStyles": ["w3", "f1"],
                "roomSpent": 100,
            },
        }

        res1 = await client.post(
            "/api/v1/sync",
            headers=sync_headers(),
            json={"knownRevision": 0, "payload": payload_a},
        )
        assert res1.status_code == 200
        body1 = res1.json()
        assert body1["changed"] is True
        assert body1["revision"] == 1
        assert "snapshot" in body1

        backups = list(settings.backups_dir.glob("streak_backup_*.json"))
        assert len(backups) == 1

        h1_b = _habit(
            "h-run",
            "Morning Run",
            completions={
                "02-03-2026": {"date": "02-03-2026", "numberOfCompletions": 1},
                "03-03-2026": {"date": "03-03-2026", "numberOfCompletions": 1},
            },
        )
        t1_b = _todo("t-1", "Buy coffee", done=True)

        payload_b = {
            "app": "streak",
            "version": 2,
            "device": "dev-b",
            "changes": {"h-run": now - 6000, "t-1": now - 1000},
            "deleted": {"t-del": now - 1000},
            "cleared": {},
            "days": {
                "h-run|01-03-2026": now - 1000,
                "h-run|03-03-2026": now - 1000,
            },
            "habits": [h1_b],
            "todos": [t1_b],
            "settings": {
                "roomOwned": {"rug_olive": 2, "sofa_gold": 1},
                "roomStyles": ["w3", "w5"],
                "roomSpent": 250,
            },
        }

        res2 = await client.post(
            "/api/v1/sync",
            headers=sync_headers(),
            json={"knownRevision": 1, "payload": payload_b},
        )
        assert res2.status_code == 200
        body2 = res2.json()
        assert body2["changed"] is True
        assert body2["revision"] == 2
        snap = body2["snapshot"]

        merged_habit = snap["habits"][0]
        assert sorted(merged_habit["completions"].keys()) == ["02-03-2026", "03-03-2026"]
        assert len(snap["todos"]) == 1
        assert snap["todos"][0]["id"] == "t-1"
        assert snap["todos"][0]["done"] is True
        assert "t-del" in snap["deleted"]
        assert snap["settings"]["roomOwned"] == {"rug_olive": 2, "sofa_gold": 1}
        assert set(snap["settings"]["roomStyles"]) == {"w3", "f1", "w5"}
        assert snap["settings"]["roomSpent"] == 250

        res3 = await client.post(
            "/api/v1/sync",
            headers=sync_headers(),
            json={"knownRevision": 2, "payload": {}},
        )
        body3 = res3.json()
        assert body3["changed"] is False
        assert body3["revision"] == 2
        assert "snapshot" not in body3


async def test_expired_tombstone_ignored_and_cleared_cutoff(app):
    async with open_client(app) as client:
        now = int(time.time() * 1000)
        h_initial = _habit(
            "h-read",
            "Read",
            completions={
                "01-01-2026": {"date": "01-01-2026", "numberOfCompletions": 1},
                "10-03-2026": {"date": "10-03-2026", "numberOfCompletions": 1},
            },
        )
        await client.post(
            "/api/v1/sync",
            headers=sync_headers(),
            json={
                "knownRevision": 0,
                "payload": {
                    "app": "streak",
                    "changes": {"h-read": now - 2000},
                    "habits": [h_initial],
                },
            },
        )

        # Device B cleared progress at 2026-02-01 (1769904000000)
        cut_ms = 1769904000000
        h_cleared = _habit(
            "h-read",
            "Read",
            completions={
                "10-03-2026": {"date": "10-03-2026", "numberOfCompletions": 1},
            },
        )
        res = await client.post(
            "/api/v1/sync",
            headers=sync_headers(),
            json={
                "knownRevision": 1,
                "payload": {
                    "app": "streak",
                    "changes": {"h-read": now - 1000},
                    "deleted": {"ancient-item": now - FORGET_AFTER_MS - 10000},
                    "cleared": {"h-read": cut_ms},
                    "habits": [h_cleared],
                },
            },
        )
        snap = res.json()["snapshot"]
        assert "ancient-item" not in snap["deleted"]
        assert list(snap["habits"][0]["completions"].keys()) == ["10-03-2026"]

        # Stale Device A pushing pre-cutoff completion cannot resurrect it
        res2 = await client.post(
            "/api/v1/sync",
            headers=sync_headers(),
            json={
                "knownRevision": 1,
                "payload": {
                    "app": "streak",
                    "changes": {"h-read": now - 2000},
                    "habits": [h_initial],
                },
            },
        )
        snap2 = res2.json()["snapshot"]
        assert list(snap2["habits"][0]["completions"].keys()) == ["10-03-2026"]


async def test_mcp_streamable_http_tools_and_sse_broadcast(app):
    async with open_client(app) as client:
        queue = app.state.broadcaster.subscribe()
        try:
            init_req = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            }
            r_init = await client.post("/mcp/", headers=mcp_headers(), json=init_req)
            assert r_init.status_code == 200, r_init.text

            r_tools = await client.post(
                "/mcp/",
                headers=mcp_headers(),
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            )
            assert r_tools.status_code == 200
            tool_names = {
                t["name"] for t in _parse_mcp_json(r_tools)["result"]["tools"]
            }
            assert {
                "get_today_overview",
                "list_habits",
                "check_in_habit",
                "create_habit",
                "create_todo",
                "complete_todo",
                "add_habit_note",
            }.issubset(tool_names)

            r_create_h = await client.post(
                "/mcp/",
                headers=mcp_headers(),
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "create_habit",
                        "arguments": {"name": "Drink Water", "per_day_target": 4, "unit_label": "cups"},
                    },
                },
            )
            assert r_create_h.status_code == 200
            created_h = json.loads(
                _parse_mcp_json(r_create_h)["result"]["content"][0]["text"]
            )
            habit_id = created_h["habit"]["id"]
            ev1 = await asyncio.wait_for(queue.get(), timeout=1.0)
            assert ev1.source == "mcp"
            assert ev1.revision == 1

            r_checkin = await client.post(
                "/mcp/",
                headers=mcp_headers(),
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "check_in_habit",
                        "arguments": {
                            "habit_id": habit_id,
                            "count": 4,
                            "note": "Finished 4 cups today!",
                        },
                    },
                },
            )
            assert r_checkin.status_code == 200
            ev2 = await asyncio.wait_for(queue.get(), timeout=1.0)
            assert ev2.revision == 2

            r_todo = await client.post(
                "/mcp/",
                headers=mcp_headers(),
                json={
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "create_todo",
                        "arguments": {"text": "Review weekly goals", "priority": 2},
                    },
                },
            )
            todo_id = json.loads(
                _parse_mcp_json(r_todo)["result"]["content"][0]["text"]
            )["todo"]["id"]
            await asyncio.wait_for(queue.get(), timeout=1.0)

            r_done = await client.post(
                "/mcp/",
                headers=mcp_headers(),
                json={
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {
                        "name": "complete_todo",
                        "arguments": {"todo_id": todo_id, "done": True},
                    },
                },
            )
            assert r_done.status_code == 200
            await asyncio.wait_for(queue.get(), timeout=1.0)

            r_ov = await client.post(
                "/mcp/",
                headers=mcp_headers(),
                json={
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {"name": "get_today_overview", "arguments": {}},
                },
            )
            overview = json.loads(
                _parse_mcp_json(r_ov)["result"]["content"][0]["text"]
            )
            assert overview["habitsCompletedCount"] == 1
            assert overview["habitsTotalCount"] == 1
            assert len(overview["notes"]) == 1

            r_sync = await client.post(
                "/api/v1/sync",
                headers=sync_headers(),
                json={"knownRevision": 0, "payload": {}},
            )
            snap = r_sync.json()["snapshot"]
            assert len(snap["habits"]) == 1
            assert len(snap["habits"][0]["completions"]) == 1
            assert len(snap["todos"]) == 1
            assert snap["todos"][0]["done"] is True
            assert len(snap["notes"]) == 1
        finally:
            app.state.broadcaster.unsubscribe(queue)


def _parse_mcp_json(response: httpx.Response) -> dict:
    ct = response.headers.get("content-type", "")
    if "text/event-stream" in ct:
        for line in response.text.splitlines():
            if line.startswith("data: "):
                return json.loads(line[6:])
    return response.json()
