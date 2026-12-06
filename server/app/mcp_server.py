from __future__ import annotations

import asyncio
import inspect
import json
from typing import Any

from mcp.server.fastmcp import FastMCP

from app.events import EventBroadcaster
from app.merge import SyncEngine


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

    def _emit(rev: int) -> None:
        broadcaster.publish(revision=rev, source="mcp")

    @mcp.tool()
    def get_today_overview(date: str | None = None) -> str:
        """Get habits completion progress, due/open todos, notes, and focus sessions for a date (YYYY-MM-DD or DD-MM-YYYY, default today)."""
        return json.dumps(engine.get_today_overview(date), ensure_ascii=False)

    @mcp.tool()
    def list_habits(include_archived: bool = False) -> str:
        """List all Streak habits with their schedules, targets, and completion history."""
        return json.dumps(
            engine.list_habits(include_archived=include_archived), ensure_ascii=False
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
        _emit(rev)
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
        _emit(rev)
        return json.dumps({"habit": habit, "revision": rev}, ensure_ascii=False)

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
        _emit(rev)
        return json.dumps({"habit": habit, "revision": rev}, ensure_ascii=False)

    @mcp.tool()
    def list_todos(
        status: str = "open",
        project: str | None = None,
        tag: str | None = None,
        date: str | None = None,
    ) -> str:
        """List Streak todos filtered by status ('open', 'done', or 'all'), project, tag, or date."""
        return json.dumps(
            engine.list_todos(
                status=status, project=project, tag=tag, target_date=date
            ),
            ensure_ascii=False,
        )

    @mcp.tool()
    def create_todo(
        text: str,
        date: str | None = None,
        priority: int = 0,
        project: str = "",
        tags: list[str] | None = None,
        estimate: int | None = None,
    ) -> str:
        """Create a new todo item in Streak. Priority: 0=none, 1=low, 2=medium, 3=high."""
        todo, rev = engine.create_todo(
            text=text,
            target_date=date,
            priority=priority,
            project=project,
            tags=tags,
            estimate=estimate,
        )
        _emit(rev)
        return json.dumps({"todo": todo, "revision": rev}, ensure_ascii=False)

    @mcp.tool()
    def complete_todo(todo_id: str, done: bool = True) -> str:
        """Mark a Streak todo as completed (or reopen it when done=False)."""
        todo, rev = engine.complete_todo(todo_id=todo_id, done=done)
        _emit(rev)
        return json.dumps({"todo": todo, "revision": rev}, ensure_ascii=False)

    @mcp.tool()
    def update_todo(
        todo_id: str,
        text: str | None = None,
        date: str | None = None,
        priority: int | None = None,
        project: str | None = None,
        tags: list[str] | None = None,
    ) -> str:
        """Update an existing Streak todo's text, due date, priority, project, or tags."""
        todo, rev = engine.update_todo(
            todo_id=todo_id,
            text=text,
            target_date=date,
            priority=priority,
            project=project,
            tags=tags,
        )
        _emit(rev)
        return json.dumps({"todo": todo, "revision": rev}, ensure_ascii=False)

    @mcp.tool()
    def list_notes(habit_id: str | None = None, limit: int = 30) -> str:
        """List habit notes, optionally filtered by habit_id."""
        return json.dumps(
            engine.list_notes(habit_id=habit_id, limit=limit), ensure_ascii=False
        )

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
        _emit(rev)
        return json.dumps({"note": note, "revision": rev}, ensure_ascii=False)

    @mcp.tool()
    def list_focus_sessions(days: int = 14) -> str:
        """List recent focus timer sessions within the past N days."""
        return json.dumps(
            engine.list_focus_sessions(days=days), ensure_ascii=False
        )

    return mcp
