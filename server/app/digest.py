"""Daily Streak digest pushed into the Personal AI Hub.

The Hub is the single MCP entry point and also the long-term memory store, so a
daily episode is what lets a later AI conversation remember *why* a habit was
missed instead of only seeing the current counters.

Design notes:

* The digest carries raw user text (habit notes, miss reasons, todo titles) on
  purpose — the user asked for原文, and the Hub's consolidation pipeline is what
  turns it into durable memory.
* Idempotency lives in the local ``digest_log`` table rather than in the Hub:
  ``episodes.external_ref`` has no unique constraint there, so a local claim is
  the only way to guarantee "once per day".
* Attachment paths are never included (same redaction rule as the MCP tools).
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from app.config import Settings
from app.db import Database
from app.merge import SyncEngine, format_day_key

log = logging.getLogger("streak.digest")

NOTE_TYPE_LABELS = {
    "note": "记录",
    "planned": "计划",
    "completed": "完成",
}

_HUB_USER_AGENT = "Streak-Digest/1.0"


@dataclass
class DigestContent:
    day: date
    summary: str
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def day_key(self) -> str:
        return format_day_key(self.day)

    @property
    def title(self) -> str:
        return f"Streak 每日摘要 · {self.day.isoformat()}"

    @property
    def external_ref(self) -> str:
        return f"streak-digest-{self.day.isoformat()}"


def _completion_count(habit: dict[str, Any], day_key: str) -> float:
    comp = (habit.get("completions") or {}).get(day_key)
    if not isinstance(comp, dict):
        return 0.0
    raw = comp.get("numberOfCompletions", comp.get("count", 1))
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.0


def _format_number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _overdue_days(day_key: str, due_key: str, day: date) -> int:
    try:
        due = datetime.strptime(due_key, "%d-%m-%Y").date()
    except (TypeError, ValueError):
        return 0
    return max(0, (day - due).days)


def build_digest(engine: SyncEngine, day: date) -> DigestContent:
    """Collect one day of habits, notes, todos and focus into a Markdown digest."""
    day_key = format_day_key(day)
    iso = day.isoformat()
    snap = engine.export_snapshot()

    habit_names: dict[str, str] = {}
    habits_done: list[str] = []
    habits_missed: list[str] = []
    for habit in sorted(snap.get("habits", []), key=lambda x: int(x.get("order", 0) or 0)):
        if habit.get("archived"):
            continue
        name = str(habit.get("name") or "").strip() or "未命名习惯"
        habit_names[str(habit.get("id") or "")] = name
        count = _completion_count(habit, day_key)
        target = float(habit.get("numberOfCompletionsPerDay", 1) or 1)
        unit = str(habit.get("unitLabel") or "").strip()
        progress = f"{_format_number(count)}/{_format_number(target)}"
        if unit:
            progress = f"{progress} {unit}"
        if count >= target:
            habits_done.append(f"- ✅ {name}（{progress}）")
        else:
            reason = str((habit.get("missReasons") or {}).get(day_key) or "").strip()
            suffix = f"（中断原因：{reason}）" if reason else ""
            habits_missed.append(f"- ❌ {name}（{progress}）{suffix}")

    notes_today = [n for n in snap.get("notes", []) if n.get("date") == day_key]
    note_lines: list[str] = []
    for note in sorted(notes_today, key=lambda x: str(x.get("createdAt") or "")):
        label = NOTE_TYPE_LABELS.get(str(note.get("type") or "note"), "记录")
        owner = habit_names.get(str(note.get("habitId") or ""), "未关联习惯")
        text = str(note.get("text") or "").strip()
        if not text:
            continue
        body = text.replace("\n", "\n  ")
        note_lines.append(f"- [{label}] {owner}：{body}")

    todos_today = [t for t in snap.get("todos", []) if t.get("date") == day_key]
    done_lines: list[str] = []
    open_lines: list[str] = []
    for todo in sorted(todos_today, key=lambda x: str(x.get("createdAt") or "")):
        text = str(todo.get("text") or "").strip() or "未命名待办"
        steps = todo.get("steps") or []
        steps_suffix = ""
        if isinstance(steps, list) and steps:
            finished = sum(1 for s in steps if isinstance(s, dict) and s.get("done"))
            steps_suffix = f"（步骤 {finished}/{len(steps)}）"
        if todo.get("done"):
            done_lines.append(f"- ✅ {text}{steps_suffix}")
        else:
            open_lines.append(f"- ⬜ {text}{steps_suffix}")

    overdue_lines: list[str] = []
    for todo in snap.get("todos", []):
        if todo.get("done"):
            continue
        due_key = str(todo.get("date") or "").strip()
        if not due_key or due_key == day_key:
            continue
        days = _overdue_days(day_key, due_key, day)
        if days <= 0:
            continue
        text = str(todo.get("text") or "").strip() or "未命名待办"
        overdue_lines.append(f"- ⚠️ {text}（逾期 {days} 天）")

    focus_today = [
        f for f in snap.get("focus", []) if str(f.get("startedAt") or "").startswith(iso)
    ]
    focus_minutes = sum(int(f.get("seconds", 0) or 0) // 60 for f in focus_today)

    habits_total = len(habits_done) + len(habits_missed)
    sections: list[str] = [
        f"# Streak 每日摘要 · {iso}",
        "",
        f"习惯 {len(habits_done)}/{habits_total} 完成"
        if habits_total
        else "习惯：当天没有启用的习惯",
    ]
    if habits_done or habits_missed:
        sections.append("")
        sections.extend(habits_done)
        sections.extend(habits_missed)

    if note_lines:
        sections.extend(["", "## 习惯笔记原文", ""])
        sections.extend(note_lines)

    sections.extend(["", f"## 待办（当天 {len(todos_today)} 项）", ""])
    if done_lines or open_lines:
        sections.extend(done_lines)
        sections.extend(open_lines)
    else:
        sections.append("- 当天没有安排待办")

    if overdue_lines:
        sections.extend(["", f"## 逾期未完成（{len(overdue_lines)} 项）", ""])
        sections.extend(overdue_lines)

    sections.extend(["", "## 专注", ""])
    if focus_today:
        sections.append(f"- 共计 {focus_minutes} 分钟，{len(focus_today)} 段")
    else:
        sections.append("- 当天没有专注记录")

    summary = "\n".join(sections).strip()
    metadata = {
        "source": "streak-server",
        "day_key": day_key,
        "habits_completed": len(habits_done),
        "habits_total": habits_total,
        "notes": len(note_lines),
        "todos_total": len(todos_today),
        "todos_done": len(done_lines),
        "todos_open": len(open_lines),
        "todos_overdue": len(overdue_lines),
        "focus_minutes": focus_minutes,
    }
    return DigestContent(day=day, summary=summary, metadata=metadata)


def _already_sent(db: Database, day_key: str) -> bool:
    with db.read_connection() as conn:
        row = conn.execute(
            "SELECT day_key FROM digest_log WHERE day_key = ?", (day_key,)
        ).fetchone()
    return row is not None


def _record_sent(
    db: Database, day_key: str, episode_id: str | None, summary_chars: int
) -> None:
    with db.write_transaction() as conn:
        conn.execute(
            "INSERT INTO digest_log(day_key, sent_at, hub_episode_id, summary_chars) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(day_key) DO UPDATE SET "
            "sent_at = excluded.sent_at, hub_episode_id = excluded.hub_episode_id, "
            "summary_chars = excluded.summary_chars",
            (day_key, int(datetime.now().timestamp()), episode_id, summary_chars),
        )


def _post_episode(cfg: Settings, content: DigestContent) -> str | None:
    payload = {
        "title": content.title,
        "summary": content.summary,
        "project": "streak",
        "source_platform": "streak",
        "external_ref": content.external_ref,
        "tags": ["streak", "daily-digest"],
        "metadata": content.metadata,
        "ephemeral": False,
        "extract_memories": True,
        "occurred_at": f"{content.day.isoformat()}T23:59:00",
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url=f"{cfg.hub_base_url}/api/v1/episodes",
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg.hub_api_key}",
            "User-Agent": _HUB_USER_AGENT,
        },
    )
    with urllib.request.urlopen(request, timeout=cfg.digest_timeout_seconds) as response:
        raw = response.read().decode("utf-8")
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    for key in ("id", "episode_id", "episodeId"):
        value = parsed.get(key)
        if isinstance(value, str):
            return value
    episode = parsed.get("episode")
    if isinstance(episode, dict) and isinstance(episode.get("id"), str):
        return episode["id"]
    return None


def send_digest(cfg: Settings, db: Database, engine: SyncEngine, day: date) -> dict[str, Any]:
    """Build and push the digest for ``day``. Safe to call repeatedly."""
    day_key = format_day_key(day)
    if _already_sent(db, day_key):
        return {"day": day.isoformat(), "status": "already-sent"}
    content = build_digest(engine, day)
    episode_id = _post_episode(cfg, content)
    _record_sent(db, day_key, episode_id, len(content.summary))
    log.info(
        "digest sent for %s (%s chars, episode=%s)",
        day_key,
        len(content.summary),
        episode_id,
    )
    return {
        "day": day.isoformat(),
        "status": "sent",
        "episode_id": episode_id,
        "summary_chars": len(content.summary),
        "metadata": content.metadata,
    }


class DigestScheduler:
    """Poll every few minutes and emit yesterday's digest once per day."""

    def __init__(
        self,
        cfg: Settings,
        db: Database,
        engine: SyncEngine,
        *,
        poll_seconds: float = 300.0,
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.engine = engine
        self.poll_seconds = poll_seconds

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.hub_base_url and self.cfg.hub_api_key and self.cfg.digest_enabled)

    def due_day(self, now: datetime | None = None) -> date | None:
        """Return yesterday once the configured local hour has passed."""
        current = now or datetime.now()
        if current.hour < self.cfg.digest_hour:
            return None
        target = current.date() - timedelta(days=1)
        if _already_sent(self.db, format_day_key(target)):
            return None
        return target

    def tick(self, now: datetime | None = None) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        target = self.due_day(now)
        if target is None:
            return None
        return send_digest(self.cfg, self.db, self.engine, target)

    async def run_forever(self) -> None:
        if not self.enabled:
            log.info("digest disabled (need HUB_BASE_URL, HUB_API_KEY and DIGEST_ENABLED)")
            return
        while True:
            try:
                result = await asyncio.to_thread(self.tick)
                if result is not None:
                    log.info("digest tick: %s", result.get("status"))
            except asyncio.CancelledError:
                raise
            except urllib.error.HTTPError as exc:
                log.warning(
                    "digest push rejected by Hub: %s %s",
                    exc.code,
                    exc.read()[:200] if hasattr(exc, "read") else "",
                )
            except Exception:  # noqa: BLE001 - never kill the scheduler loop
                log.exception("digest tick failed")
            await asyncio.sleep(self.poll_seconds)
