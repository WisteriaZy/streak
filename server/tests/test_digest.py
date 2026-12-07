from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

from app.config import Settings
from app.db import Database
from app.digest import DigestScheduler, build_digest, send_digest
from app.merge import SyncEngine

DAY = date(2026, 3, 2)
DAY_KEY = "02-03-2026"


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "data_dir": tmp_path / "data",
        "sync_token": "sync-token",
        "mcp_token": "mcp-token",
        "hub_base_url": "http://127.0.0.1:18800",
        "hub_api_key": "hub-test-key",
    }
    base.update(overrides)
    return Settings(**base)


def habit(habit_id: str, name: str, completions: dict | None = None, **extra: Any) -> dict:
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
        "scheduleWeekdays": [],
        "reminders": [],
        "coverPath": "/device/habit-cover.png",
        "createdAt": "2026-03-01T08:00:00Z",
        "unitLabel": "",
        "missReasons": {},
    }
    base.update(extra)
    return base


def todo(todo_id: str, text: str, day_key: str, done: bool = False) -> dict:
    return {
        "id": todo_id,
        "text": text,
        "done": done,
        "date": day_key,
        "createdAt": "2026-03-01T08:00:00Z",
        "photos": ["/device/photo.jpg"],
        "cover": "/device/cover.jpg",
        "steps": [
            {"id": "s1", "text": "第一步", "done": True},
            {"id": "s2", "text": "第二步", "done": False},
        ],
    }


def note(note_id: str, habit_id: str, text: str, day_key: str) -> dict:
    return {
        "id": note_id,
        "habitId": habit_id,
        "date": day_key,
        "type": "note",
        "text": text,
        "createdAt": "2026-03-02T09:00:00Z",
        "photos": ["/device/note-photo.jpg"],
    }


def seed(engine: SyncEngine) -> None:
    stamp = 1_700_000_000_000
    payload = {
        "app": "streak",
        "version": 2,
        "device": "dev-test",
        "changes": {
            "h-done": stamp,
            "h-miss": stamp,
            "t-today": stamp,
            "t-overdue": stamp,
            "n-1": stamp,
            "f-1": stamp,
        },
        "deleted": {},
        "cleared": {},
        "habits": [
            habit(
                "h-done",
                "跑步",
                completions={DAY_KEY: {"date": DAY_KEY, "numberOfCompletions": 1}},
                unitLabel="次",
            ),
            habit(
                "h-miss",
                "冥想",
                missReasons={DAY_KEY: "加班到十点，第二天早起重来"},
            ),
        ],
        "todos": [
            todo("t-today", "写周报", DAY_KEY),
            todo("t-overdue", "交报告", "26-02-2026"),
        ],
        "notes": [note("n-1", "h-done", "配速 6'30\"\n最后两公里有点顶", DAY_KEY)],
        "focus": [
            {
                "id": "f-1",
                "habitId": "h-done",
                "startedAt": "2026-03-02T10:00:00Z",
                "seconds": 1500,
            }
        ],
    }
    engine.merge_payload(payload)


def test_build_digest_includes_raw_text_and_stats(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    db = Database(settings)
    engine = SyncEngine(db)
    seed(engine)

    content = build_digest(engine, DAY)

    assert content.day_key == DAY_KEY
    assert content.external_ref == "streak-digest-2026-03-02"
    assert "习惯 1/2 完成" in content.summary
    assert "✅ 跑步（1/1 次）" in content.summary
    assert "中断原因：加班到十点，第二天早起重来" in content.summary
    # raw habit note text, including the second line
    assert "配速 6'30\"" in content.summary
    assert "最后两公里有点顶" in content.summary
    assert "写周报（步骤 1/2）" in content.summary
    assert "交报告（逾期 4 天）" in content.summary
    assert "25 分钟，1 段" in content.summary
    # attachment paths must never leak, same rule as the MCP tools
    assert "/device/" not in content.summary
    assert content.metadata["habits_completed"] == 1
    assert content.metadata["habits_total"] == 2
    assert content.metadata["todos_overdue"] == 1
    assert content.metadata["focus_minutes"] == 25


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False


def test_send_digest_posts_once_with_hub_payload(tmp_path: Path, monkeypatch) -> None:
    settings = make_settings(tmp_path)
    db = Database(settings)
    engine = SyncEngine(db)
    seed(engine)

    calls: list[dict[str, Any]] = []

    def fake_urlopen(request, timeout=None):  # noqa: ANN001, ANN202
        calls.append(
            {
                "url": request.full_url,
                "body": json.loads(request.data.decode("utf-8")),
                "auth": request.get_header("Authorization"),
            }
        )
        return _FakeResponse(json.dumps({"id": "ep-123"}).encode("utf-8"))

    monkeypatch.setattr("app.digest.urllib.request.urlopen", fake_urlopen)

    first = send_digest(settings, db, engine, DAY)
    assert first["status"] == "sent"
    assert first["episode_id"] == "ep-123"
    assert len(calls) == 1
    payload = calls[0]["body"]
    assert calls[0]["url"] == "http://127.0.0.1:18800/api/v1/episodes"
    assert calls[0]["auth"] == "Bearer hub-test-key"
    assert payload["project"] == "streak"
    assert payload["source_platform"] == "streak"
    assert payload["external_ref"] == "streak-digest-2026-03-02"
    assert payload["ephemeral"] is False
    assert payload["extract_memories"] is True
    assert "中断原因：加班到十点" in payload["summary"]

    second = send_digest(settings, db, engine, DAY)
    assert second["status"] == "already-sent"
    assert len(calls) == 1


def test_scheduler_waits_for_configured_hour(tmp_path: Path, monkeypatch) -> None:
    settings = make_settings(tmp_path, digest_hour=6)
    db = Database(settings)
    engine = SyncEngine(db)
    seed(engine)

    sent: list[date] = []

    def fake_send(cfg, _db, _engine, day):  # noqa: ANN001, ANN202
        sent.append(day)
        return {"day": day.isoformat(), "status": "sent"}

    monkeypatch.setattr("app.digest.send_digest", fake_send)
    scheduler = DigestScheduler(settings, db, engine)

    assert scheduler.tick(now=datetime(2026, 3, 3, 5, 30)) is None
    assert sent == []

    scheduler.tick(now=datetime(2026, 3, 3, 6, 5))
    assert sent == [date(2026, 3, 2)]


def test_scheduler_disabled_without_hub_credentials(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, hub_api_key="")
    db = Database(settings)
    engine = SyncEngine(db)
    scheduler = DigestScheduler(settings, db, engine)
    assert scheduler.enabled is False
    assert scheduler.tick(now=datetime(2026, 3, 3, 9, 0)) is None
