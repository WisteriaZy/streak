from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from app.api import create_app
from app.config import Settings
from app.db import SCHEMA_VERSION, Database
from app.merge import (
    FORGET_AFTER_MS,
    SyncEngine,
    next_repeat_day,
    parse_time_to_minutes,
    project_habit,
    project_note,
    project_todo,
)

SYNC_TOKEN = "test-sync-token-123"
MCP_TOKEN = "test-mcp-token-456"


def make_settings(tmp_path: Path) -> Settings:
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
def engine(tmp_path: Path) -> SyncEngine:
    return SyncEngine(Database(make_settings(tmp_path)))


def _create(engine: SyncEngine, **kwargs):
    params = {"text": "Test todo"}
    params.update(kwargs)
    return engine.create_todo(**params)


# --------------------------------------------------------------------- storage


def test_schema_migrates_v1_and_stores_idempotency(tmp_path: Path):
    settings = make_settings(tmp_path)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    db_path = settings.db_path
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT INTO meta VALUES ('schema_version', '1')")
    conn.execute("INSERT INTO meta VALUES ('revision', '0')")
    conn.commit()
    conn.close()

    db = Database(settings)
    with db.read_connection() as c:
        version = c.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()["value"]
        table = c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='mcp_idempotency'"
        ).fetchone()
    assert int(version) == SCHEMA_VERSION == 2
    assert table is not None

    now = 1_700_000_000_000
    with db.write_transaction() as c:
        assert db.claim_idempotency(c, "k1", "hash-a", now)[0] == "new"
        db.store_idempotency(c, "k1", "hash-a", {"ok": True}, now)
    with db.write_transaction() as c:
        state, saved = db.claim_idempotency(c, "k1", "hash-a", now + 1)
        assert state == "replay" and saved == {"ok": True}
        assert db.claim_idempotency(c, "k1", "hash-b", now + 1)[0] == "conflict"

    with db.write_transaction() as c:
        assert db.prune_idempotency(c, now + 31 * 24 * 3600 * 1000) == 1


def test_future_schema_is_rejected(tmp_path: Path):
    settings = make_settings(tmp_path)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path)
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT INTO meta VALUES ('schema_version', '99')")
    conn.commit()
    conn.close()

    with pytest.raises(RuntimeError):
        Database(settings)


# ------------------------------------------------------------------ create


def test_create_todo_full_fields_roundtrip(engine: SyncEngine):
    todo, revision, changed = _create(
        engine,
        text="  Plan week  ",
        date="2026-12-07",
        time="09:30",
        estimate_minutes=45,
        priority=2,
        project="work",
        tags=["planning", "weekly"],
        pinned=True,
        steps=[{"text": "collect notes"}, "draft"],
        paper=3,
        repeat={"unit": "weeks", "every": 1, "weekdays": [1, 3]},
        focus_only=True,
        remind_before_minutes=15,
    )
    assert changed is True and revision == 1
    assert todo["text"] == "Plan week"
    assert todo["date"] == "07-12-2026"
    assert todo["time"] == "09:30" and todo["minutes"] == 570
    assert todo["estimate"] == 45
    assert todo["priority"] == 2
    assert todo["pinned"] is True
    assert todo["paper"] == 3
    assert [s["text"] for s in todo["steps"]] == ["collect notes", "draft"]
    assert todo["repeat"]["unit"] == 1 and todo["repeat"]["stage"] == 0
    assert todo["focusOnly"] is True and todo["remindBefore"] == 15
    assert "photos" not in todo and "cover" not in todo
    assert todo["has_photos"] is False and todo["has_cover"] is False


def test_create_todo_rejects_invalid_input(engine: SyncEngine):
    for kwargs in (
        {"text": "   "},
        {"text": "x", "priority": 4},
        {"text": "x", "paper": 9},
        {"text": "x", "estimate_minutes": 0},
        {"text": "x", "time": "25:00", "date": "2026-12-07"},
        {"text": "x", "time": "9:5", "date": "2026-12-07"},
        {"text": "x", "repeat": {"unit": "years", "weekdays": [1]},
         "date": "2026-12-07"},
        {"text": "x", "repeat": {"unit": "days", "every": 0},
         "date": "2026-12-07"},
        {"text": "x", "repeat": {"unit": "days"}, "date": "2026-12-07",
         "remind_before_minutes": 10},
    ):
        with pytest.raises(ValueError):
            _create(engine, **kwargs)


def test_create_todo_requires_date_for_time_and_repeat(engine: SyncEngine):
    with pytest.raises(ValueError):
        _create(engine, time="10:00")
    with pytest.raises(ValueError):
        _create(engine, repeat={"unit": "days", "every": 1})


def test_create_idempotency_replay_and_conflict(engine: SyncEngine):
    first, revision, changed = _create(
        engine,
        text="Water plants",
        date="2026-12-07",
        steps=[{"text": "fill can"}, {"text": "water"}],
        idempotency_key="plant-1",
    )
    assert changed is True and revision == 1

    replay, replay_revision, replay_changed = _create(
        engine,
        text="Water plants",
        date="2026-12-07",
        steps=[{"text": "fill can"}, {"text": "water"}],
        idempotency_key="plant-1",
    )
    assert replay_changed is False
    assert replay["id"] == first["id"]
    assert replay_revision == revision == 1
    assert len(engine.list_todos(status="all")) == 1

    with pytest.raises(ValueError):
        _create(engine, text="Something else", idempotency_key="plant-1")


# ------------------------------------------------------------------ update


def test_update_todo_clear_semantics(engine: SyncEngine):
    todo, _, _ = _create(
        engine,
        text="Deep work",
        date="2026-12-07",
        time="09:00",
        estimate_minutes=90,
        repeat={"unit": "days", "every": 1},
        remind_before_minutes=30,
    )
    todo_id = todo["id"]

    with pytest.raises(ValueError):
        engine.update_todo(todo_id)

    with pytest.raises(ValueError):
        engine.update_todo(todo_id, clear_date=True, date="2026-12-08")

    cleared, revision, changed = engine.update_todo(todo_id, clear_date=True)
    assert changed is True
    assert cleared["date"] == "" and cleared["minutes"] is None
    assert cleared["time"] is None
    assert "repeat" not in cleared and "remindBefore" not in cleared

    with_estimate, _, _ = engine.update_todo(todo_id, estimate_minutes=25)
    assert with_estimate["estimate"] == 25
    without_estimate, _, _ = engine.update_todo(todo_id, clear_estimate=True)
    assert without_estimate["estimate"] is None

    restored_date, _, _ = engine.update_todo(todo_id, date="2026-12-09")
    assert restored_date["date"] == "09-12-2026"
    timed, _, _ = engine.update_todo(todo_id, time="18:15")
    assert timed["minutes"] == 18 * 60 + 15
    assert timed["time"] == "18:15"


def test_update_todo_noop_and_optimistic_lock(engine: SyncEngine):
    todo, revision, _ = _create(engine, text="Read book")
    noop, same_revision, changed = engine.update_todo(
        todo["id"], text="Read book"
    )
    assert changed is False and same_revision == revision

    engine.update_todo(todo["id"], text="Read two books")
    with pytest.raises(ValueError):
        engine.update_todo(todo["id"], text="Stale", expected_updated_at=1)


def test_update_todo_rejects_empty_text(engine: SyncEngine):
    todo, _, _ = _create(engine, text="Read book")
    with pytest.raises(ValueError):
        engine.update_todo(todo["id"], text="   ")


# ------------------------------------------------------------ list / search


def test_list_todos_backwards_compatible_array(engine: SyncEngine):
    _create(engine, text="A", date="2026-12-07")
    _create(engine, text="B")
    done, _, _ = _create(engine, text="C")
    engine.complete_todo(done["id"])

    default = engine.list_todos()
    assert isinstance(default, list)
    assert {t["text"] for t in default} == {"A", "B"}
    assert len(engine.list_todos(status="done")) == 1
    assert len(engine.list_todos(status="all")) == 3
    assert [t["text"] for t in engine.list_todos(project="")] != []
    assert len(engine.list_todos(tag="none")) == 0
    assert len(engine.list_todos(date="2026-12-07")) == 1
    assert [t["text"] for t in engine.list_todos(query="a")] == ["A"]


def test_search_todos_page_pagination(engine: SyncEngine):
    for index in range(5):
        _create(engine, text=f"Task {index}", project="p")

    page = engine.search_todos_page(project="p", query="task", limit=2, offset=0)
    assert page["total"] == 5 and len(page["items"]) == 2 and page["hasMore"]
    assert [t["text"] for t in page["items"]] == ["Task 0", "Task 1"]

    last = engine.search_todos_page(project="p", limit=2, offset=4)
    assert len(last["items"]) == 1 and last["hasMore"] is False

    with pytest.raises(ValueError):
        engine.search_todos_page(limit=0)
    with pytest.raises(ValueError):
        engine.search_todos_page(status="bogus")


# ------------------------------------------------------------------- steps


def test_todo_steps_are_atomic(engine: SyncEngine):
    todo, _, _ = _create(engine, text="Trip", steps=[{"text": "book"}])
    first_step = todo["steps"][0]["id"]

    added, revision = engine.add_todo_step(todo["id"], "pack")
    assert revision > 0 and len(added["steps"]) == 2
    second_step = [s["id"] for s in added["steps"] if s["text"] == "pack"][0]

    renamed, _ = engine.update_todo_step(todo["id"], first_step, "book hotel")
    texts = {s["id"]: s["text"] for s in renamed["steps"]}
    assert texts[first_step] == "book hotel"
    assert texts[second_step] == "pack"

    checked, _, changed = engine.complete_todo_step(todo["id"], second_step)
    assert changed is True
    assert [s["done"] for s in checked["steps"]] == [False, True]

    same, _, changed_again = engine.complete_todo_step(todo["id"], second_step)
    assert changed_again is False and same["steps"] == checked["steps"]

    removed, _ = engine.remove_todo_step(todo["id"], first_step)
    assert [s["id"] for s in removed["steps"]] == [second_step]

    with pytest.raises(ValueError):
        engine.add_todo_step(todo["id"], "  ")
    with pytest.raises(ValueError):
        engine.remove_todo_step(todo["id"], "missing")


# -------------------------------------------------------------- completion


def test_complete_todo_is_idempotent_and_rejects_repeat(engine: SyncEngine):
    todo, revision, _ = _create(engine, text="Plain")
    done, done_revision, changed = engine.complete_todo(todo["id"])
    assert changed is True and done["done"] is True
    assert done_revision == revision + 1

    again, same_revision, changed_again = engine.complete_todo(todo["id"])
    assert changed_again is False and same_revision == done_revision

    reopened, _, reopened_changed = engine.complete_todo(todo["id"], done=False)
    assert reopened_changed is True and reopened["done"] is False
    assert reopened["doneAt"] is None

    repeating, _, _ = _create(
        engine, text="Daily", date="2026-12-07",
        repeat={"unit": "days", "every": 1},
    )
    with pytest.raises(ValueError):
        engine.complete_todo(repeating["id"])


def test_next_repeat_day_matches_streak_rules():
    from datetime import date

    daily = {"unit": 0, "every": 2, "stage": 0}
    assert next_repeat_day(daily, date(2026, 12, 7), date(2026, 12, 7)) == date(
        2026, 12, 9
    )
    weekly = {"unit": 1, "every": 1, "weekdays": [1, 3], "stage": 0}
    # Monday 2026-12-07 -> next is Wednesday 2026-12-09.
    assert next_repeat_day(weekly, date(2026, 12, 7), date(2026, 12, 7)) == date(
        2026, 12, 9
    )
    spaced = {"unit": 0, "every": 1, "spaced": True, "stage": 0}
    assert next_repeat_day(spaced, date(2026, 12, 7), date(2026, 12, 7)) == date(
        2026, 12, 8
    )
    catch_up = {"unit": 0, "every": 1, "stage": 0}
    assert next_repeat_day(
        catch_up, date(2026, 12, 7), date(2026, 12, 10)
    ) == date(2026, 12, 11)


def test_complete_todo_occurrence_advances_and_replays(engine: SyncEngine):
    todo, _, _ = _create(
        engine,
        text="Journal",
        date="2026-12-07",
        repeat={"unit": "days", "every": 1},
        steps=[{"text": "write"}],
    )

    result, revision, changed = engine.complete_todo_occurrence(
        todo["id"], "2026-12-07", "occ-1", today_date="2026-12-07"
    )
    assert changed is True
    assert result["completed"]["done"] is True
    assert result["completed"]["text"] == "Journal"
    assert result["next"]["date"] == "08-12-2026"
    assert [s["done"] for s in result["next"]["steps"]] == [False]
    assert revision == 2

    replay, replay_revision, replay_changed = engine.complete_todo_occurrence(
        todo["id"], "2026-12-07", "occ-1", today_date="2026-12-07"
    )
    assert replay_changed is False and replay_revision == revision
    assert replay["completed"]["id"] == result["completed"]["id"]
    assert len(engine.list_todos(status="all")) == 2

    with pytest.raises(ValueError):
        engine.complete_todo_occurrence(todo["id"], "2026-12-07", "occ-2")
    with pytest.raises(ValueError):
        engine.complete_todo_occurrence(
            todo["id"], "2026-12-07", "occ-1", today_date="2026-12-09"
        )


def test_complete_todo_occurrence_requires_key_and_matching_date(engine: SyncEngine):
    todo, _, _ = _create(
        engine, text="Weekly", date="2026-12-07",
        repeat={"unit": "weeks", "every": 1, "weekdays": [1]},
    )
    with pytest.raises(ValueError):
        engine.complete_todo_occurrence(todo["id"], "2026-12-07", "")
    with pytest.raises(ValueError):
        engine.complete_todo_occurrence(todo["id"], "2026-12-14", "occ-x")

    plain, _, _ = _create(engine, text="No repeat")
    with pytest.raises(ValueError):
        engine.complete_todo_occurrence(plain["id"], "", "occ-y")


# ----------------------------------------------------------- delete/restore


def test_delete_preview_tombstone_and_restore(engine: SyncEngine):
    todo, revision, _ = _create(engine, text="Disposable")
    todo_id = todo["id"]

    preview = engine.delete_todo(todo_id)
    assert preview["requiresConfirmation"] is True
    assert preview["deleted"] is False
    assert engine.get_todo(todo_id)["text"] == "Disposable"

    deleted = engine.delete_todo(todo_id, confirm=True)
    assert deleted["deleted"] is True and deleted["revision"] == revision + 1
    with pytest.raises(ValueError):
        engine.get_todo(todo_id)
    tombstone = engine.get_todo(todo_id, include_deleted=True)
    assert tombstone["deleted"] is True and "text" not in tombstone
    assert engine.list_todos(status="all") == []

    repeat_delete = engine.delete_todo(todo_id, confirm=True)
    assert repeat_delete.get("unchanged") is True

    restore_preview = engine.restore_todo(todo_id)
    assert restore_preview["requiresConfirmation"] is True

    restored = engine.restore_todo(todo_id, confirm=True)
    assert restored["restored"] is True
    assert engine.get_todo(todo_id)["text"] == "Disposable"


def test_expired_tombstone_cannot_restore(engine: SyncEngine):
    todo, _, _ = _create(engine, text="Old")
    engine.delete_todo(todo["id"], confirm=True)
    stale = 1_000
    with engine.db.write_transaction() as conn:
        conn.execute(
            "UPDATE entities SET deleted_at = ? WHERE kind='todo' AND id=?",
            (stale, todo["id"]),
        )
    with pytest.raises(ValueError):
        engine.restore_todo(todo["id"], confirm=True)


# --------------------------------------------------------------- MCP layer


@asynccontextmanager
async def open_client(app):
    async with app.state.mcp.session_manager.run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            yield client


def _mcp_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {MCP_TOKEN}",
        "Accept": "application/json, text/event-stream",
    }


def _parse_mcp(response: httpx.Response) -> dict:
    if "text/event-stream" in response.headers.get("content-type", ""):
        for line in response.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[len("data:") :].strip())
        raise AssertionError("no SSE data line")
    return response.json()


async def _call(client, name: str, arguments: dict) -> dict:
    response = await client.post(
        "/mcp/",
        headers=_mcp_headers(),
        json={
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert response.status_code == 200, response.text
    payload = _parse_mcp(response)
    assert "error" not in payload, payload
    text = payload["result"]["content"][0]["text"]
    return json.loads(text)


def test_mcp_todo_schema_events_and_redaction(tmp_path: Path):
    app = create_app(make_settings(tmp_path))

    async def scenario():
        async with open_client(app) as client:
            await client.post(
                "/mcp/",
                headers=_mcp_headers(),
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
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
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                )
            )
            tools = {t["name"]: t for t in listed["result"]["tools"]}
            for name in (
                "get_todo",
                "list_todos",
                "search_todos_page",
                "create_todo",
                "update_todo",
                "complete_todo",
                "complete_todo_occurrence",
                "add_todo_step",
                "update_todo_step",
                "complete_todo_step",
                "remove_todo_step",
                "delete_todo",
                "restore_todo",
            ):
                assert name in tools, name

            create_schema = tools["create_todo"]["inputSchema"]
            assert "text" in create_schema["required"]
            props = create_schema["properties"]
            estimate_schema = props["estimate_minutes"]
            assert "type" in estimate_schema or "anyOf" in estimate_schema
            assert props["paper"]["default"] == -1
            update_schema = tools["update_todo"]["inputSchema"]
            assert "todo_id" in update_schema["required"]
            assert "clear_date" in update_schema["properties"]

            queue = app.state.broadcaster.subscribe()
            try:
                created = await _call(
                    client,
                    "create_todo",
                    {
                        "text": "MCP task",
                        "date": "2026-12-07",
                        "time": "08:45",
                        "estimate_minutes": 20,
                        "steps": [{"text": "step one"}],
                    },
                )
                todo_id = created["todo"]["id"]
                assert created["todo"]["time"] == "08:45"
                assert "photos" not in created["todo"]
                event = await asyncio.wait_for(queue.get(), timeout=1.0)
                assert event.source == "mcp"

                fetched = await _call(client, "get_todo", {"todo_id": todo_id})
                assert fetched["has_photos"] is False

                page = await _call(client, "search_todos_page", {"query": "mcp"})
                assert page["total"] == 1

                updated = await _call(
                    client,
                    "update_todo",
                    {"todo_id": todo_id, "clear_time": True, "pinned": True},
                )
                assert updated["todo"]["minutes"] is None
                assert updated["todo"]["pinned"] is True
                await asyncio.wait_for(queue.get(), timeout=1.0)

                completed = await _call(
                    client, "complete_todo", {"todo_id": todo_id}
                )
                assert completed["todo"]["done"] is True
                await asyncio.wait_for(queue.get(), timeout=1.0)

                preview = await _call(
                    client, "delete_todo", {"todo_id": todo_id}
                )
                assert preview["requiresConfirmation"] is True

                removed = await _call(
                    client, "delete_todo", {"todo_id": todo_id, "confirm": True}
                )
                assert removed["deleted"] is True
                await asyncio.wait_for(queue.get(), timeout=1.0)

                restored = await _call(
                    client, "restore_todo", {"todo_id": todo_id, "confirm": True}
                )
                assert restored["restored"] is True
                await asyncio.wait_for(queue.get(), timeout=1.0)

                sync = await client.post(
                    "/api/v1/sync",
                    headers={"Authorization": f"Bearer {SYNC_TOKEN}"},
                    json={"knownRevision": 0, "payload": {}},
                )
                snapshot = sync.json()["snapshot"]
                assert [t["id"] for t in snapshot["todos"]] == [todo_id]
                assert "photos" in snapshot["todos"][0]
            finally:
                app.state.broadcaster.unsubscribe(queue)

    asyncio.run(scenario())


def test_projection_strips_attachment_paths():
    projected = project_todo(
        {
            "id": "t1",
            "text": "x",
            "photos": ["/home/secret/photo.jpg"],
            "cover": "C:\\Users\\me\\cover.png",
            "minutes": 600,
        }
    )
    assert "photos" not in projected and "cover" not in projected
    assert projected["has_photos"] is True and projected["has_cover"] is True
    assert projected["time"] == "10:00"
    assert "/home/secret" not in json.dumps(projected)


def test_time_parsing_edges():
    assert parse_time_to_minutes("00:00") == 0
    assert parse_time_to_minutes("23:59") == 1439
    assert parse_time_to_minutes(None) is None
    for bad in ("", " ", "24:00", "12:60", "12", "aa:bb"):
        with pytest.raises(ValueError):
            parse_time_to_minutes(bad)


def test_forget_window_constant_is_120_days():
    assert FORGET_AFTER_MS == 120 * 24 * 60 * 60 * 1000


def test_habit_and_note_projection_strip_local_paths():
    habit = project_habit(
        {
            "id": "h1",
            "name": "Run",
            "coverPath": "/data/user/0/com.streak/app_flutter/cover.jpg",
            "bookCoverPath": "C:\\Users\\me\\book.png",
        }
    )
    assert "coverPath" not in habit and "bookCoverPath" not in habit
    assert habit["has_cover"] is True and habit["has_book_cover"] is True

    note = project_note(
        {"id": "n1", "text": "felt good", "photos": ["/storage/emulated/0/DCIM/a.jpg"]}
    )
    assert "photos" not in note and note["has_photos"] is True

    blob = json.dumps({"habit": habit, "note": note})
    assert "/data/user" not in blob and "/storage/emulated" not in blob
    assert "Users" not in blob


def test_mcp_habit_and_note_redaction(tmp_path: Path):
    app = create_app(make_settings(tmp_path))

    async def scenario():
        async with open_client(app) as client:
            await client.post(
                "/mcp/",
                headers=_mcp_headers(),
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest", "version": "1.0"},
                    },
                },
            )
            pushed = await client.post(
                "/api/v1/sync",
                headers={"Authorization": f"Bearer {SYNC_TOKEN}"},
                json={
                    "knownRevision": 0,
                    "payload": {
                        "habits": [
                            {
                                "id": "habit-1",
                                "name": "Run",
                                "coverPath": "/data/user/0/app/cover.jpg",
                                "bookCoverPath": "/data/user/0/app/book.jpg",
                                "numberOfCompletionsPerDay": 1,
                                "createdAt": "2026-03-01T08:00:00Z",
                            }
                        ],
                        "notes": [
                            {
                                "id": "note-1",
                                "habitId": "habit-1",
                                "date": "07-12-2026",
                                "type": 0,
                                "text": "felt good",
                                "photos": ["/storage/emulated/0/DCIM/a.jpg"],
                                "createdAt": "2026-12-07T09:00:00Z",
                            }
                        ],
                    },
                },
            )
            assert pushed.status_code == 200, pushed.text

            habits = await _call(client, "list_habits", {})
            assert isinstance(habits, list) and len(habits) == 1
            assert "coverPath" not in habits[0] and "bookCoverPath" not in habits[0]
            assert habits[0]["has_cover"] is True

            notes = await _call(client, "list_notes", {})
            assert isinstance(notes, list) and len(notes) == 1
            assert "photos" not in notes[0] and notes[0]["has_photos"] is True

            overview = await _call(client, "get_today_overview", {"date": "2026-12-07"})
            blob = json.dumps(overview)
            assert "/data/user" not in blob and "/storage/emulated" not in blob

            created = await _call(client, "create_habit", {"name": "Read"})
            assert "coverPath" not in created["habit"]
            assert created["habit"]["has_cover"] is False

            updated = await _call(
                client,
                "update_habit",
                {"habit_id": created["habit"]["id"], "name": "Read more"},
            )
            assert "bookCoverPath" not in updated["habit"]

    asyncio.run(scenario())
