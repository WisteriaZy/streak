from __future__ import annotations

import inspect
import json
from typing import Any

from mcp.server.fastmcp import FastMCP

from app.events import EventBroadcaster
from app.merge import SyncEngine, project_habit, project_note


def create_mcp_server(
    engine: SyncEngine, broadcaster: EventBroadcaster
) -> FastMCP:
    kwargs: dict[str, Any] = {
        "name": "Streak",
        "stateless_http": True,
        "streamable_http_path": "/",
    }
    try:
        from mcp.server.transport_security import TransportSecuritySettings

        sig = inspect.signature(FastMCP.__init__)
        if "transport_security" in sig.parameters:
            kwargs["transport_security"] = TransportSecuritySettings(
                enable_dns_rebinding_protection=False
            )
    except Exception:
        pass

    mcp = FastMCP(**kwargs)

    def _finish(revision: int, changed: bool) -> None:
        """Back up and notify once, only after a real committed mutation."""
        if not changed:
            return
        engine.db.write_json_backup(engine.export_snapshot())
        broadcaster.publish(revision=revision, source="mcp")

    # ------------------------------------------------------------- overview

    @mcp.tool()
    def get_today_overview(date: str | None = None) -> str:
        """Get habit progress, due/open todos, notes and focus sessions for a date (YYYY-MM-DD or DD-MM-YYYY, default today). Attachment paths are never returned."""
        return json.dumps(engine.get_today_overview(date), ensure_ascii=False)

    # ---------------------------------------------------------------- todos

    @mcp.tool()
    def get_todo(todo_id: str) -> str:
        """Read one todo by id. Returns has_photos/has_cover booleans instead of device-local attachment paths."""
        return json.dumps(engine.get_todo(todo_id), ensure_ascii=False)

    @mcp.tool()
    def list_todos(
        status: str = "open",
        project: str | None = None,
        tag: str | None = None,
        date: str | None = None,
        query: str | None = None,
        pinned: bool | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> str:
        """List todos as a JSON array. status: open|done|all. tag is a single tag string. query matches todo text case-insensitively. limit 1..100 (omit for all); offset >= 0. Sorted by createdAt then id."""
        return json.dumps(
            engine.list_todos(
                status=status,
                project=project,
                tag=tag,
                date=date,
                query=query,
                pinned=pinned,
                limit=limit,
                offset=offset,
            ),
            ensure_ascii=False,
        )

    @mcp.tool()
    def search_todos_page(
        status: str = "open",
        project: str | None = None,
        tag: str | None = None,
        date: str | None = None,
        query: str | None = None,
        pinned: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """Search todos with pagination. Returns {items,total,limit,offset,hasMore}. Same filters as list_todos; limit 1..100."""
        return json.dumps(
            engine.search_todos_page(
                status=status,
                project=project,
                tag=tag,
                date=date,
                query=query,
                pinned=pinned,
                limit=limit,
                offset=offset,
            ),
            ensure_ascii=False,
        )

    @mcp.tool()
    def create_todo(
        text: str,
        date: str | None = None,
        time: str | None = None,
        estimate_minutes: int | None = None,
        priority: int = 0,
        project: str = "",
        tags: list[str] | None = None,
        pinned: bool = False,
        steps: list[dict[str, Any]] | None = None,
        paper: int = -1,
        repeat: dict[str, Any] | None = None,
        focus_only: bool = False,
        remind_before_minutes: int | None = None,
        idempotency_key: str | None = None,
    ) -> str:
        """Create a todo.

date: YYYY-MM-DD or DD-MM-YYYY. time: HH:MM (24h), requires date.
estimate_minutes: expected duration 1..1440 (distinct from time). priority: 0 none,1 low,2 medium,3 high.
steps: [{text, done?}]. paper: -1 none or 0..8.
repeat: {unit: days|weeks|months|years, every>=1, weekdays:[1..7], by_weekday, day, from_done, last_day, spaced}; requires date; stage is server-owned.
remind_before_minutes: 0..10080, requires time.
idempotency_key: reuse on retry; same key+payload returns the original todo without a new revision."""
        todo, revision, changed = engine.create_todo(
            text=text,
            date=date,
            priority=priority,
            project=project,
            tags=tags,
            time=time,
            estimate_minutes=estimate_minutes,
            pinned=pinned,
            steps=steps,
            paper=paper,
            repeat=repeat,
            focus_only=focus_only,
            remind_before_minutes=remind_before_minutes,
            idempotency_key=idempotency_key,
        )
        _finish(revision, changed)
        return json.dumps({"todo": todo, "revision": revision}, ensure_ascii=False)

    @mcp.tool()
    def update_todo(
        todo_id: str,
        text: str | None = None,
        date: str | None = None,
        time: str | None = None,
        estimate_minutes: int | None = None,
        priority: int | None = None,
        project: str | None = None,
        tags: list[str] | None = None,
        pinned: bool | None = None,
        steps: list[dict[str, Any]] | None = None,
        paper: int | None = None,
        repeat: dict[str, Any] | None = None,
        focus_only: bool | None = None,
        remind_before_minutes: int | None = None,
        clear_date: bool = False,
        clear_time: bool = False,
        clear_estimate: bool = False,
        clear_repeat: bool = False,
        clear_reminder: bool = False,
        expected_updated_at: int | None = None,
    ) -> str:
        """Update a todo. Omitted fields stay unchanged; use clear_* flags to clear.

clear_date also clears time, reminder and repeat. clear_time also clears the reminder.
Passing a clear flag together with a new value for the same field is rejected.
expected_updated_at: optional optimistic lock; mismatch returns a conflict error.
Completion state is changed only by complete_todo / complete_todo_occurrence."""
        todo, revision, changed = engine.update_todo(
            todo_id=todo_id,
            text=text,
            date=date,
            priority=priority,
            project=project,
            tags=tags,
            time=time,
            estimate_minutes=estimate_minutes,
            pinned=pinned,
            steps=steps,
            paper=paper,
            repeat=repeat,
            focus_only=focus_only,
            remind_before_minutes=remind_before_minutes,
            clear_date=clear_date,
            clear_time=clear_time,
            clear_estimate=clear_estimate,
            clear_repeat=clear_repeat,
            clear_reminder=clear_reminder,
            expected_updated_at=expected_updated_at,
        )
        _finish(revision, changed)
        return json.dumps({"todo": todo, "revision": revision}, ensure_ascii=False)

    @mcp.tool()
    def complete_todo(todo_id: str, done: bool = True) -> str:
        """Mark a non-repeating todo completed or reopen it. Repeating todos are rejected; use complete_todo_occurrence instead."""
        todo, revision, changed = engine.complete_todo(todo_id=todo_id, done=done)
        _finish(revision, changed)
        return json.dumps({"todo": todo, "revision": revision}, ensure_ascii=False)

    @mcp.tool()
    def complete_todo_occurrence(
        todo_id: str,
        occurrence_date: str,
        idempotency_key: str,
        today_date: str | None = None,
    ) -> str:
        """Complete one occurrence of a repeating todo.

occurrence_date must equal the todo's current date. today_date is the caller's logical current date used to advance the recurrence (defaults to server date). Creates a completed history todo and advances the source todo to its next occurrence. Retrying with the same idempotency_key returns the saved result without advancing again."""
        payload, revision, changed = engine.complete_todo_occurrence(
            todo_id=todo_id,
            occurrence_date=occurrence_date,
            idempotency_key=idempotency_key,
            today_date=today_date,
        )
        _finish(revision, changed)
        return json.dumps(payload, ensure_ascii=False)

    @mcp.tool()
    def add_todo_step(todo_id: str, text: str) -> str:
        """Append a checklist step to a todo. The server generates its id."""
        todo, revision = engine.add_todo_step(todo_id=todo_id, text=text)
        _finish(revision, True)
        return json.dumps({"todo": todo, "revision": revision}, ensure_ascii=False)

    @mcp.tool()
    def update_todo_step(todo_id: str, step_id: str, text: str) -> str:
        """Rename one checklist step, leaving other steps untouched."""
        todo, revision = engine.update_todo_step(
            todo_id=todo_id, step_id=step_id, text=text
        )
        _finish(revision, True)
        return json.dumps({"todo": todo, "revision": revision}, ensure_ascii=False)

    @mcp.tool()
    def complete_todo_step(
        todo_id: str, step_id: str, done: bool = True
    ) -> str:
        """Check or uncheck one checklist step. Setting the current state again is a no-op."""
        todo, revision, changed = engine.complete_todo_step(
            todo_id=todo_id, step_id=step_id, done=done
        )
        _finish(revision, changed)
        return json.dumps({"todo": todo, "revision": revision}, ensure_ascii=False)

    @mcp.tool()
    def remove_todo_step(todo_id: str, step_id: str) -> str:
        """Delete one checklist step from a todo."""
        todo, revision = engine.remove_todo_step(
            todo_id=todo_id, step_id=step_id
        )
        _finish(revision, True)
        return json.dumps({"todo": todo, "revision": revision}, ensure_ascii=False)

    @mcp.tool()
    def delete_todo(todo_id: str, confirm: bool = False) -> str:
        """Delete one todo. Without confirm=true this only returns a preview and writes nothing. A confirmed delete is a tombstone that clients sync as a deletion and that can be restored within 120 days."""
        result = engine.delete_todo(todo_id=todo_id, confirm=confirm)
        _finish(
            int(result.get("revision") or 0),
            bool(result.get("deleted")) and not result.get("unchanged"),
        )
        return json.dumps(result, ensure_ascii=False)

    @mcp.tool()
    def restore_todo(todo_id: str, confirm: bool = False) -> str:
        """Restore a deleted todo. Without confirm=true this only previews. Only tombstones inside the 120-day window with retained data can be restored."""
        result = engine.restore_todo(todo_id=todo_id, confirm=confirm)
        _finish(int(result.get("revision") or 0), bool(result.get("restored")))
        return json.dumps(result, ensure_ascii=False)

    # --------------------------------------------------------------- habits

    @mcp.tool()
    def list_habits(include_archived: bool = False) -> str:
        """List all Streak habits with their schedules, targets, and completion history."""
        habits = engine.list_habits(include_archived=include_archived)
        return json.dumps(
            [project_habit(h) for h in habits], ensure_ascii=False
        )

    @mcp.tool()
    def get_habit_stats(habit_id: str, days: int = 30) -> str:
        """Get completion statistics, recent daily entries, and miss reasons for a habit."""
        return json.dumps(
            engine.get_habit_stats(habit_id=habit_id, days=days), ensure_ascii=False
        )

    @mcp.tool()
    def check_in_habit(
        habit_id: str,
        date: str | None = None,
        count: float | None = None,
        increment: bool = False,
        note: str | None = None,
    ) -> str:
        """Check in or update completion count for a habit on a date (default today), optionally attaching a note."""
        res, rev = engine.check_in_habit(
            habit_id=habit_id,
            target_date=date,
            count=count,
            increment=increment,
            note=note,
        )
        _finish(rev, True)
        return json.dumps(res, ensure_ascii=False)

    @mcp.tool()
    def create_habit(
        name: str,
        description: str = "",
        icon: str = "target",
        per_day_target: int = 1,
        unit_label: str = "",
        category: str = "",
    ) -> str:
        """Create a new habit in Streak."""
        habit, rev = engine.create_habit(
            name=name,
            description=description,
            icon=icon,
            per_day_target=per_day_target,
            unit_label=unit_label,
            category=category,
        )
        _finish(rev, True)
        return json.dumps(
            {"habit": project_habit(habit), "revision": rev}, ensure_ascii=False
        )

    @mcp.tool()
    def update_habit(
        habit_id: str,
        name: str | None = None,
        description: str | None = None,
        per_day_target: int | None = None,
        archived: bool | None = None,
    ) -> str:
        """Update an existing habit's name, description, daily target, or archived status."""
        habit, rev = engine.update_habit(
            habit_id=habit_id,
            name=name,
            description=description,
            per_day_target=per_day_target,
            archived=archived,
        )
        _finish(rev, True)
        return json.dumps(
            {"habit": project_habit(habit), "revision": rev}, ensure_ascii=False
        )

    # ---------------------------------------------------------------- notes

    @mcp.tool()
    def list_notes(habit_id: str | None = None, limit: int = 30) -> str:
        """List habit notes, optionally filtered by habit_id."""
        notes = engine.list_notes(habit_id=habit_id, limit=limit)
        return json.dumps([project_note(n) for n in notes], ensure_ascii=False)

    @mcp.tool()
    def add_habit_note(
        habit_id: str,
        text: str,
        date: str | None = None,
        note_type: str = "note",
    ) -> str:
        """Add a journal/progress note attached to a habit (note_type: 'note', 'planned', or 'completed')."""
        note, rev = engine.add_habit_note(
            habit_id=habit_id, text=text, target_date=date, note_type=note_type
        )
        _finish(rev, True)
        return json.dumps(
            {"note": project_note(note), "revision": rev}, ensure_ascii=False
        )

    @mcp.tool()
    def list_focus_sessions(days: int = 14) -> str:
        """List recent focus timer sessions within the past N days."""
        return json.dumps(engine.list_focus_sessions(days=days), ensure_ascii=False)

    return mcp
