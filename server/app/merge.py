from __future__ import annotations

import json
import sqlite3
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

from app.db import Database

FORGET_AFTER_MS = 120 * 24 * 60 * 60 * 1000
ENTITY_KINDS = ("habit", "note", "focus", "todo", "todoTag", "category")


@dataclass(frozen=True)
class MergeResult:
    revision: int
    changed: bool
    server_time: str


def now_ms() -> int:
    return int(time.time() * 1000)


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_day_key(day_key: str | None) -> date | None:
    """Parse Streak's DD-MM-YYYY dayKey into a date object."""
    if not isinstance(day_key, str) or len(day_key) != 10:
        return None
    try:
        day = int(day_key[0:2])
        month = int(day_key[3:5])
        year = int(day_key[6:10])
        return date(year, month, day)
    except (ValueError, TypeError):
        return None


def format_day_key(d: date) -> str:
    return f"{d.day:02d}-{d.month:02d}-{d.year:04d}"


def normalize_date_to_day_key(value: str | None) -> str:
    """Accept YYYY-MM-DD or DD-MM-YYYY (or None for today) and return DD-MM-YYYY."""
    if not value:
        return format_day_key(datetime.now().date())
    value = value.strip()
    parsed = parse_day_key(value)
    if parsed is not None:
        return format_day_key(parsed)
    try:
        iso = date.fromisoformat(value[:10])
        return format_day_key(iso)
    except ValueError as exc:
        raise ValueError(
            f"Invalid date format '{value}'. Use YYYY-MM-DD or DD-MM-YYYY."
        ) from exc


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _int_stamps(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for k, v in raw.items():
        if isinstance(v, int) and not isinstance(v, bool):
            out[str(k)] = v
    return out


def _later(a: int | None, b: int | None) -> int | None:
    if a is None:
        return b
    if b is None or a >= b:
        return a
    return b


def _filter_since(
    completions: dict[str, dict[str, Any]],
    cut: int | None,
    known: int | None,
) -> dict[str, dict[str, Any]]:
    if cut is None or cut == known:
        return dict(completions)
    cut_dt = datetime.fromtimestamp(cut / 1000.0).date()
    out: dict[str, dict[str, Any]] = {}
    for day_key, comp in completions.items():
        raw_date = comp.get("date") if isinstance(comp, dict) else day_key
        d = parse_day_key(raw_date if isinstance(raw_date, str) else day_key)
        if d is None or d > cut_dt:
            out[day_key] = comp
    return out


def merge_completions(
    ours: dict[str, dict[str, Any]],
    theirs: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Python port of FolderSync.mergeCompletions."""
    out: dict[str, dict[str, Any]] = dict(ours)
    for day_key, other in theirs.items():
        if not isinstance(other, dict):
            continue
        mine = out.get(day_key)
        if mine is None:
            out[day_key] = dict(other)
            continue
        mine_count = float(mine.get("numberOfCompletions", mine.get("count", 1)))
        other_count = float(other.get("numberOfCompletions", other.get("count", 1)))
        mine_marks = list(mine.get("marks") or [])
        other_marks = list(other.get("marks") or [])
        if other_count > mine_count or (
            other_count == mine_count and len(other_marks) > len(mine_marks)
        ):
            kept, spare = other, mine
        else:
            kept, spare = mine, other

        hour = kept.get("hour") if kept.get("hour") is not None else spare.get("hour")
        minute = (
            kept.get("minute") if kept.get("hour") is not None else spare.get("minute")
        )
        steps = sorted(
            {
                *(str(s) for s in (mine.get("steps") or [])),
                *(str(s) for s in (other.get("steps") or [])),
            }
        )
        kept_spent = float(kept.get("spent") or 0)
        spare_spent = float(spare.get("spent") or 0)
        spent = kept_spent if kept_spent > 0 else spare_spent
        kept_marks = list(kept.get("marks") or [])

        merged: dict[str, Any] = {
            "date": kept.get("date", day_key),
            "numberOfCompletions": float(
                kept.get("numberOfCompletions", kept.get("count", 1))
            ),
        }
        if hour is not None:
            merged["hour"] = int(hour)
        if minute is not None:
            merged["minute"] = int(minute)
        if kept_marks:
            merged["marks"] = kept_marks
        if steps:
            merged["steps"] = steps
        if spent > 0:
            merged["spent"] = spent
        out[day_key] = merged
    return out


def _merge_room_settings(
    conn: sqlite3.Connection,
    incoming_settings: dict[str, Any],
    ts: int,
) -> bool:
    if not incoming_settings:
        return False
    changed = False

    def get_setting(key: str, default: Any = None) -> Any:
        row = conn.execute(
            "SELECT value_json FROM settings WHERE key = ?", (key,)
        ).fetchone()
        return json.loads(row["value_json"]) if row else default

    def set_setting(key: str, val: Any) -> None:
        nonlocal changed
        encoded = _canonical(val)
        existing = conn.execute(
            "SELECT value_json FROM settings WHERE key = ?", (key,)
        ).fetchone()
        if existing and existing["value_json"] == encoded:
            return
        conn.execute(
            "INSERT INTO settings(key, value_json, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
            (key, encoded, ts),
        )
        changed = True

    if "roomOwned" in incoming_settings and isinstance(
        incoming_settings["roomOwned"], dict
    ):
        ours_owned = get_setting("roomOwned", {})
        if not isinstance(ours_owned, dict):
            ours_owned = {}
        merged_owned = dict(ours_owned)
        for item_id, count in incoming_settings["roomOwned"].items():
            if isinstance(count, int) and count > int(merged_owned.get(item_id, 0)):
                merged_owned[item_id] = count
        set_setting("roomOwned", merged_owned)

    if "roomStyles" in incoming_settings and isinstance(
        incoming_settings["roomStyles"], list
    ):
        ours_styles = get_setting("roomStyles", [])
        if not isinstance(ours_styles, list):
            ours_styles = []
        merged_styles = list(
            dict.fromkeys(
                [
                    *ours_styles,
                    *[s for s in incoming_settings["roomStyles"] if isinstance(s, str)],
                ]
            )
        )
        set_setting("roomStyles", merged_styles)

    if "roomSpent" in incoming_settings and isinstance(
        incoming_settings["roomSpent"], int
    ):
        ours_spent = get_setting("roomSpent", 0)
        if not isinstance(ours_spent, int):
            ours_spent = 0
        set_setting("roomSpent", max(ours_spent, incoming_settings["roomSpent"]))

    for key, val in incoming_settings.items():
        if key in {"roomOwned", "roomStyles", "roomSpent"}:
            continue
        if val is None:
            continue
        set_setting(key, val)

    return changed


class SyncEngine:
    """Merge engine aligned with Streak's FolderSync._take() semantics."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def _load_entity(
        self, conn: sqlite3.Connection, kind: str, entity_id: str
    ) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT kind, id, payload_json, updated_at, deleted_at FROM entities WHERE kind = ? AND id = ?",
            (kind, entity_id),
        ).fetchone()

    def _prune_old_marks(self, conn: sqlite3.Connection, now: int) -> None:
        cutoff = now - FORGET_AFTER_MS
        conn.execute(
            "DELETE FROM entities WHERE deleted_at IS NOT NULL AND deleted_at < ?",
            (cutoff,),
        )
        conn.execute(
            "DELETE FROM habit_days WHERE completion_json IS NULL AND updated_at < ?",
            (cutoff,),
        )

    def _cascade_delete_habit_children(
        self, conn: sqlite3.Connection, habit_id: str, del_at: int
    ) -> bool:
        changed = False
        rows = conn.execute(
            "SELECT kind, id, payload_json, deleted_at FROM entities WHERE kind IN ('note', 'focus') AND deleted_at IS NULL"
        ).fetchall()
        for r in rows:
            try:
                data = json.loads(r["payload_json"])
            except Exception:
                continue
            if data.get("habitId") == habit_id:
                conn.execute(
                    "UPDATE entities SET deleted_at = ?, updated_at = 0 WHERE kind = ? AND id = ?",
                    (del_at, r["kind"], r["id"]),
                )
                changed = True
        return changed

    def merge_payload(self, payload: dict[str, Any]) -> MergeResult:
        """Merge an incoming Streak BackupService payload into SQLite."""
        ts = now_ms()
        stamps = _int_stamps(payload.get("changes"))
        deleted = _int_stamps(payload.get("deleted"))
        cleared = _int_stamps(payload.get("cleared"))
        incoming_days = _int_stamps(payload.get("days"))
        changed = False

        with self.db.write_transaction() as conn:
            self._prune_old_marks(conn, ts)

            # 1. Process tombstones (deleted)
            for entity_id, del_at in deleted.items():
                if del_at < ts - FORGET_AFTER_MS:
                    continue
                rows = conn.execute(
                    "SELECT kind, updated_at, deleted_at FROM entities WHERE id = ?",
                    (entity_id,),
                ).fetchall()
                if not rows:
                    conn.execute(
                        "INSERT INTO entities(kind, id, payload_json, updated_at, deleted_at) "
                        "VALUES ('tombstone', ?, '{}', 0, ?)",
                        (entity_id, del_at),
                    )
                    changed = True
                    continue
                for row in rows:
                    known_del = row["deleted_at"]
                    if known_del is not None and known_del >= del_at:
                        continue
                    if row["updated_at"] > del_at:
                        continue
                    kind = row["kind"]
                    conn.execute(
                        "UPDATE entities SET deleted_at = ?, updated_at = 0 WHERE kind = ? AND id = ?",
                        (del_at, kind, entity_id),
                    )
                    changed = True
                    if kind == "habit":
                        self._cascade_delete_habit_children(conn, entity_id, del_at)

            # 2. Merge habits + per-day completions
            incoming_habits = payload.get("habits") or []
            if isinstance(incoming_habits, list):
                for raw_habit in incoming_habits:
                    if not isinstance(raw_habit, dict) or not raw_habit.get("id"):
                        continue
                    if self._merge_habit(
                        conn, raw_habit, stamps, cleared, incoming_days, ts
                    ):
                        changed = True

            # Also apply any incoming day-level tombstones/updates for existing habits not listed or already processed
            if self._apply_remaining_days(conn, incoming_days, ts):
                changed = True

            # 3. Merge categories
            incoming_categories = payload.get("categories") or []
            if isinstance(incoming_categories, list):
                for raw_cat in incoming_categories:
                    if not isinstance(raw_cat, dict) or not raw_cat.get("id"):
                        continue
                    if self._merge_generic_entity(
                        conn, "category", raw_cat, stamps.get(str(raw_cat["id"])), ts
                    ):
                        changed = True

            # Track deleted habits so orphan notes/focus are skipped
            deleted_habit_ids = {
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM entities WHERE kind IN ('habit', 'tombstone') AND deleted_at IS NOT NULL"
                ).fetchall()
            }
            active_habit_ids = {
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM entities WHERE kind = 'habit' AND deleted_at IS NULL"
                ).fetchall()
            }

            def is_orphan(habit_id: Any) -> bool:
                if not isinstance(habit_id, str) or not habit_id:
                    return False
                return habit_id not in active_habit_ids and habit_id in deleted_habit_ids

            # 4. Merge notes, focus, todos, todoTags
            for kind, key in (
                ("note", "notes"),
                ("focus", "focus"),
                ("todo", "todos"),
                ("todoTag", "todoTags"),
            ):
                items = payload.get(key) or []
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, dict) or not item.get("id"):
                        continue
                    if kind in ("note", "focus") and is_orphan(item.get("habitId")):
                        continue
                    entity_id = str(item["id"])
                    if self._merge_generic_entity(
                        conn, kind, item, stamps.get(entity_id), ts
                    ):
                        changed = True

            # 5. Merge settings & room purchases
            incoming_settings = payload.get("settings")
            if isinstance(incoming_settings, dict):
                if _merge_room_settings(conn, incoming_settings, ts):
                    changed = True

            if changed:
                rev = self.db.bump_revision(conn)
            else:
                rev = self.db.get_revision(conn)

        return MergeResult(revision=rev, changed=changed, server_time=utc_iso())

    def _check_tombstone(
        self, conn: sqlite3.Connection, entity_id: str, their_stamp: int | None
    ) -> tuple[bool, bool]:
        """Return (is_buried, was_revived). Clears generic tombstone if revived."""
        row = conn.execute(
            "SELECT kind, deleted_at FROM entities WHERE id = ? AND deleted_at IS NOT NULL LIMIT 1",
            (entity_id,),
        ).fetchone()
        if row is None:
            return False, False
        gone = row["deleted_at"]
        if their_stamp is None or their_stamp <= gone:
            return True, False
        if row["kind"] == "tombstone":
            conn.execute(
                "DELETE FROM entities WHERE kind = 'tombstone' AND id = ?",
                (entity_id,),
            )
        return False, True

    def _merge_habit(
        self,
        conn: sqlite3.Connection,
        theirs: dict[str, Any],
        stamps: dict[str, int],
        cleared: dict[str, int],
        incoming_days: dict[str, int],
        ts: int,
    ) -> bool:
        habit_id = str(theirs["id"])
        their_stamp = stamps.get(habit_id)
        buried, revived = self._check_tombstone(conn, habit_id, their_stamp)
        if buried:
            return False

        existing = self._load_entity(conn, "habit", habit_id)
        ours_meta: dict[str, Any] | None = None
        our_updated = 0
        if existing is not None and existing["deleted_at"] is None:
            ours_meta = json.loads(existing["payload_json"])
            our_updated = int(existing["updated_at"] or 0)

        their_newer = (
            (our_updated == 0)
            if their_stamp is None
            else (our_updated == 0 or their_stamp > our_updated)
        )
        if ours_meta is None:
            their_newer = True

        # Cleared cutoffs
        cut_row = conn.execute(
            "SELECT cleared_at FROM habit_cleared WHERE habit_id = ?", (habit_id,)
        ).fetchone()
        our_cut = int(cut_row["cleared_at"]) if cut_row else None
        their_cut = cleared.get(habit_id)
        cut = _later(our_cut, their_cut)

        changed = revived
        if cut is not None and cut != our_cut:
            conn.execute(
                "INSERT INTO habit_cleared(habit_id, cleared_at) VALUES (?, ?) "
                "ON CONFLICT(habit_id) DO UPDATE SET cleared_at = excluded.cleared_at",
                (habit_id, cut),
            )
            changed = True

        # Load existing habit_days
        day_rows = conn.execute(
            "SELECT day_key, completion_json, updated_at FROM habit_days WHERE habit_id = ?",
            (habit_id,),
        ).fetchall()
        our_comps: dict[str, dict[str, Any]] = {}
        our_day_stamps: dict[str, int] = {}
        for r in day_rows:
            dk = r["day_key"]
            if r["updated_at"]:
                our_day_stamps[dk] = int(r["updated_at"])
            if r["completion_json"] is not None:
                our_comps[dk] = json.loads(r["completion_json"])

        our_comps = _filter_since(our_comps, cut, our_cut)
        raw_their_comps = theirs.get("completions")
        their_comps: dict[str, dict[str, Any]] = (
            dict(raw_their_comps) if isinstance(raw_their_comps, dict) else {}
        )
        their_comps = _filter_since(their_comps, cut, their_cut)

        # Prune stored habit_days at or before cut
        if cut is not None and cut != our_cut:
            cut_dt = datetime.fromtimestamp(cut / 1000.0).date()
            for dk in list(our_day_stamps.keys()):
                d = parse_day_key(dk)
                if d is not None and d <= cut_dt:
                    conn.execute(
                        "DELETE FROM habit_days WHERE habit_id = ? AND day_key = ?",
                        (habit_id, dk),
                    )
                    our_day_stamps.pop(dk, None)
                    our_comps.pop(dk, None)

        # Merge completions per day
        fallback = merge_completions(our_comps, their_comps)
        prefix = f"{habit_id}|"
        their_day_stamps = {
            k[len(prefix) :]: v
            for k, v in incoming_days.items()
            if k.startswith(prefix)
        }
        all_days = (
            set(our_comps.keys())
            | set(their_comps.keys())
            | set(our_day_stamps.keys())
            | set(their_day_stamps.keys())
        )
        final_comps: dict[str, dict[str, Any]] = {}
        for dk in all_days:
            mine_ts = our_day_stamps.get(dk)
            other_ts = their_day_stamps.get(dk)
            if mine_ts is None and other_ts is None:
                picked = fallback.get(dk)
                win_ts = their_stamp or our_updated or ts
            else:
                theirs_win = other_ts is not None and (
                    mine_ts is None or other_ts > mine_ts
                )
                picked = their_comps.get(dk) if theirs_win else our_comps.get(dk)
                win_ts = other_ts if theirs_win else mine_ts

            if picked is not None:
                final_comps[dk] = picked
            encoded_comp = _canonical(picked) if picked is not None else None
            prev_row = conn.execute(
                "SELECT completion_json, updated_at FROM habit_days WHERE habit_id = ? AND day_key = ?",
                (habit_id, dk),
            ).fetchone()
            if (
                prev_row is None
                or prev_row["completion_json"] != encoded_comp
                or (win_ts is not None and int(prev_row["updated_at"]) != win_ts)
            ):
                conn.execute(
                    "INSERT INTO habit_days(habit_id, day_key, completion_json, updated_at) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(habit_id, day_key) DO UPDATE SET "
                    "completion_json = excluded.completion_json, updated_at = excluded.updated_at",
                    (habit_id, dk, encoded_comp, int(win_ts or ts)),
                )
                changed = True

        # Merge habit metadata (excluding completions stored in habit_days)
        base = dict(theirs) if their_newer else dict(ours_meta or theirs)
        ours_miss = (
            dict((ours_meta or {}).get("missReasons") or {})
            if isinstance((ours_meta or {}).get("missReasons"), dict)
            else {}
        )
        theirs_miss = (
            dict(theirs.get("missReasons") or {})
            if isinstance(theirs.get("missReasons"), dict)
            else {}
        )
        merged_miss = (
            {**ours_miss, **theirs_miss}
            if their_newer
            else {**theirs_miss, **ours_miss}
        )
        base["missReasons"] = merged_miss
        base.pop("completions", None)

        new_updated = (
            their_stamp
            if (their_newer and their_stamp is not None)
            else (our_updated if our_updated > 0 else (their_stamp or ts))
        )
        encoded_meta = _canonical(base)
        if (
            existing is None
            or existing["deleted_at"] is not None
            or existing["payload_json"] != encoded_meta
            or int(existing["updated_at"]) != int(new_updated)
        ):
            conn.execute(
                "INSERT INTO entities(kind, id, payload_json, updated_at, deleted_at) "
                "VALUES ('habit', ?, ?, ?, NULL) "
                "ON CONFLICT(kind, id) DO UPDATE SET "
                "payload_json = excluded.payload_json, updated_at = excluded.updated_at, deleted_at = NULL",
                (habit_id, encoded_meta, int(new_updated)),
            )
            changed = True

        return changed

    def _apply_remaining_days(
        self,
        conn: sqlite3.Connection,
        incoming_days: dict[str, int],
        ts: int,
    ) -> bool:
        changed = False
        for composite, other_ts in incoming_days.items():
            if "|" not in composite:
                continue
            habit_id, dk = composite.split("|", 1)
            row = conn.execute(
                "SELECT completion_json, updated_at FROM habit_days WHERE habit_id = ? AND day_key = ?",
                (habit_id, dk),
            ).fetchone()
            if row is not None and other_ts > int(row["updated_at"] or 0):
                # If the habit itself wasn't in payload.habits, only bump timestamp if higher
                conn.execute(
                    "UPDATE habit_days SET updated_at = ? WHERE habit_id = ? AND day_key = ?",
                    (other_ts, habit_id, dk),
                )
                changed = True
        return changed

    def _merge_generic_entity(
        self,
        conn: sqlite3.Connection,
        kind: str,
        theirs: dict[str, Any],
        their_stamp: int | None,
        ts: int,
    ) -> bool:
        entity_id = str(theirs["id"])
        buried, revived = self._check_tombstone(conn, entity_id, their_stamp)
        if buried:
            return False

        existing = self._load_entity(conn, kind, entity_id)
        if existing is not None and existing["deleted_at"] is None:
            our_updated = int(existing["updated_at"] or 0)
            theirs_newer = (
                (our_updated == 0)
                if their_stamp is None
                else (our_updated == 0 or their_stamp > our_updated)
            )
            if not theirs_newer:
                return revived
            if existing["payload_json"] == _canonical(theirs) and (
                their_stamp is None or our_updated == their_stamp
            ):
                return revived

        new_updated = (
            their_stamp
            if their_stamp is not None
            else (
                int(existing["updated_at"])
                if existing is not None and existing["updated_at"]
                else ts
            )
        )
        conn.execute(
            "INSERT INTO entities(kind, id, payload_json, updated_at, deleted_at) "
            "VALUES (?, ?, ?, ?, NULL) "
            "ON CONFLICT(kind, id) DO UPDATE SET "
            "payload_json = excluded.payload_json, updated_at = excluded.updated_at, deleted_at = NULL",
            (kind, entity_id, _canonical(theirs), int(new_updated)),
        )
        return True

    def export_snapshot(self, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
        """Build a complete native Streak BackupService-compatible JSON snapshot."""
        if conn is None:
            with self.db.read_connection() as c:
                return self.export_snapshot(c)

        now = now_ms()
        cutoff = now - FORGET_AFTER_MS

        # Load all completions grouped by habit_id
        days_map: dict[str, int] = {}
        completions_by_habit: dict[str, dict[str, dict[str, Any]]] = {}
        for r in conn.execute(
            "SELECT habit_id, day_key, completion_json, updated_at FROM habit_days"
        ).fetchall():
            hid = r["habit_id"]
            dk = r["day_key"]
            upd = int(r["updated_at"] or 0)
            if upd > 0 and upd >= cutoff:
                days_map[f"{hid}|{dk}"] = upd
            if r["completion_json"] is not None:
                completions_by_habit.setdefault(hid, {})[dk] = json.loads(
                    r["completion_json"]
                )

        cleared_map: dict[str, int] = {}
        for r in conn.execute("SELECT habit_id, cleared_at FROM habit_cleared").fetchall():
            cleared_map[r["habit_id"]] = int(r["cleared_at"])

        changes_map: dict[str, int] = {}
        deleted_map: dict[str, int] = {}
        by_kind: dict[str, list[dict[str, Any]]] = {k: [] for k in ENTITY_KINDS}

        for r in conn.execute(
            "SELECT kind, id, payload_json, updated_at, deleted_at FROM entities"
        ).fetchall():
            kind = r["kind"]
            eid = r["id"]
            del_at = r["deleted_at"]
            upd_at = int(r["updated_at"] or 0)
            if del_at is not None:
                if del_at >= cutoff:
                    deleted_map[eid] = int(del_at)
                continue
            if upd_at > 0:
                changes_map[eid] = upd_at
            if kind not in by_kind:
                continue
            obj = json.loads(r["payload_json"])
            if kind == "habit":
                obj["completions"] = completions_by_habit.get(eid, {})
            by_kind[kind].append(obj)

        settings_map: dict[str, Any] = {}
        for r in conn.execute("SELECT key, value_json FROM settings").fetchall():
            settings_map[r["key"]] = json.loads(r["value_json"])

        return {
            "app": "streak",
            "version": 2,
            "exportedAt": utc_iso(),
            "device": self.db.settings.server_device_id,
            "changes": changes_map,
            "deleted": deleted_map,
            "cleared": cleared_map,
            "days": days_map,
            "habits": by_kind["habit"],
            "categories": by_kind["category"],
            "notes": by_kind["note"],
            "focus": by_kind["focus"],
            "todos": by_kind["todo"],
            "todoTags": by_kind["todoTag"],
            "settings": settings_map,
        }

    # ------------------------------------------------------------------ #
    # High-level query & mutation helpers used by MCP tools              #
    # ------------------------------------------------------------------ #

    def list_habits(self, include_archived: bool = False) -> list[dict[str, Any]]:
        snap = self.export_snapshot()
        habits = snap["habits"]
        if not include_archived:
            habits = [h for h in habits if not h.get("archived", False)]
        habits.sort(key=lambda h: int(h.get("order", 0)))
        return habits

    def get_habit_stats(self, habit_id: str, days: int = 30) -> dict[str, Any]:
        snap = self.export_snapshot()
        habit = next((h for h in snap["habits"] if h["id"] == habit_id), None)
        if habit is None:
            raise ValueError(f"Habit '{habit_id}' not found.")
        completions: dict[str, Any] = habit.get("completions") or {}
        today = datetime.now().date()
        start = today - timedelta(days=max(1, days) - 1)
        recent: list[dict[str, Any]] = []
        completed_days = 0
        total_count = 0.0
        target = float(habit.get("numberOfCompletionsPerDay", 1) or 1)
        for i in range(max(1, days)):
            d = start + timedelta(days=i)
            dk = format_day_key(d)
            comp = completions.get(dk)
            cnt = (
                float(comp.get("numberOfCompletions", comp.get("count", 1)))
                if isinstance(comp, dict)
                else 0.0
            )
            if cnt >= target:
                completed_days += 1
            total_count += cnt
            if comp is not None:
                recent.append({"date": d.isoformat(), "dayKey": dk, "completion": comp})
        return {
            "id": habit["id"],
            "name": habit.get("name", ""),
            "kind": habit.get("kind", 0),
            "perDayTarget": target,
            "unitLabel": habit.get("unitLabel", ""),
            "windowDays": max(1, days),
            "completedDays": completed_days,
            "totalCount": total_count,
            "totalAllTimeDays": len(completions),
            "recentCompletions": recent,
            "missReasons": habit.get("missReasons") or {},
        }

    def check_in_habit(
        self,
        habit_id: str,
        target_date: str | None = None,
        count: float | None = None,
        increment: bool = False,
        note: str | None = None,
    ) -> tuple[dict[str, Any], int]:
        dk = normalize_date_to_day_key(target_date)
        ts = now_ms()
        with self.db.write_transaction() as conn:
            row = self._load_entity(conn, "habit", habit_id)
            if row is None or row["deleted_at"] is not None:
                raise ValueError(f"Habit '{habit_id}' not found.")
            habit = json.loads(row["payload_json"])
            target = float(habit.get("numberOfCompletionsPerDay", 1) or 1)
            step = float(habit.get("incrementAmount", 1) or 1)

            day_row = conn.execute(
                "SELECT completion_json FROM habit_days WHERE habit_id = ? AND day_key = ?",
                (habit_id, dk),
            ).fetchone()
            existing_comp = (
                json.loads(day_row["completion_json"])
                if day_row and day_row["completion_json"]
                else None
            )
            prev_count = (
                float(
                    existing_comp.get(
                        "numberOfCompletions", existing_comp.get("count", 0)
                    )
                )
                if existing_comp
                else 0.0
            )

            if count is not None:
                new_count = float(count)
            elif increment:
                new_count = prev_count + step
            else:
                new_count = max(target, prev_count + step) if prev_count < target else prev_count

            now_dt = datetime.now()
            minute_of_day = now_dt.hour * 60 + now_dt.minute
            if new_count <= 0:
                encoded_comp = None
                result_comp = None
            else:
                marks = list((existing_comp or {}).get("marks") or [])
                marks.append(minute_of_day)
                comp_obj: dict[str, Any] = {
                    "date": dk,
                    "numberOfCompletions": new_count,
                    "hour": now_dt.hour,
                    "minute": now_dt.minute,
                    "marks": marks,
                }
                if existing_comp and existing_comp.get("steps"):
                    comp_obj["steps"] = existing_comp["steps"]
                if existing_comp and existing_comp.get("spent"):
                    comp_obj["spent"] = existing_comp["spent"]
                encoded_comp = _canonical(comp_obj)
                result_comp = comp_obj

            conn.execute(
                "INSERT INTO habit_days(habit_id, day_key, completion_json, updated_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(habit_id, day_key) DO UPDATE SET "
                "completion_json = excluded.completion_json, updated_at = excluded.updated_at",
                (habit_id, dk, encoded_comp, ts),
            )
            conn.execute(
                "UPDATE entities SET updated_at = ? WHERE kind = 'habit' AND id = ?",
                (ts, habit_id),
            )

            created_note = None
            if note and note.strip():
                note_id = str(uuid.uuid4())
                note_obj = {
                    "id": note_id,
                    "habitId": habit_id,
                    "date": dk,
                    "type": 0,
                    "text": note.strip(),
                    "minutes": minute_of_day,
                    "photos": [],
                    "createdAt": utc_iso(),
                }
                conn.execute(
                    "INSERT INTO entities(kind, id, payload_json, updated_at, deleted_at) "
                    "VALUES ('note', ?, ?, ?, NULL)",
                    (note_id, _canonical(note_obj), ts),
                )
                created_note = note_obj

            rev = self.db.bump_revision(conn)

        return (
            {
                "habitId": habit_id,
                "habitName": habit.get("name", ""),
                "dayKey": dk,
                "completion": result_comp,
                "note": created_note,
                "revision": rev,
            },
            rev,
        )

    def create_habit(
        self,
        name: str,
        description: str = "",
        icon: str = "target",
        color: int = 0xFF7C5CFC,
        per_day_target: int = 1,
        unit_label: str = "",
        category: str = "",
    ) -> tuple[dict[str, Any], int]:
        if not name or not name.strip():
            raise ValueError("Habit name cannot be empty.")
        ts = now_ms()
        with self.db.write_transaction() as conn:
            existing_count = conn.execute(
                "SELECT COUNT(*) AS c FROM entities WHERE kind = 'habit' AND deleted_at IS NULL"
            ).fetchone()["c"]
            habit_id = str(uuid.uuid4())
            habit_obj: dict[str, Any] = {
                "id": habit_id,
                "name": name.strip(),
                "icon": icon,
                "category": category,
                "description": description.strip(),
                "color": int(color),
                "order": int(existing_count),
                "numberOfCompletionsPerDay": max(1, int(per_day_target)),
                "completions": {},
                "interval": 0,
                "targetFrequency": 1,
                "scheduleWeekdays": [],
                "scheduleEvery": 2,
                "scheduleUnit": 0,
                "reminders": [],
                "coverPath": "",
                "coverClarity": 100,
                "createdAt": utc_iso(),
                "kind": 2 if per_day_target > 1 or unit_label else 0,
                "dailyCost": 0,
                "unitLabel": unit_label,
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
                "archived": False,
            }
            stored = dict(habit_obj)
            stored.pop("completions", None)
            conn.execute(
                "INSERT INTO entities(kind, id, payload_json, updated_at, deleted_at) "
                "VALUES ('habit', ?, ?, ?, NULL)",
                (habit_id, _canonical(stored), ts),
            )
            rev = self.db.bump_revision(conn)
        return habit_obj, rev

    def update_habit(
        self,
        habit_id: str,
        name: str | None = None,
        description: str | None = None,
        per_day_target: int | None = None,
        archived: bool | None = None,
    ) -> tuple[dict[str, Any], int]:
        ts = now_ms()
        with self.db.write_transaction() as conn:
            row = self._load_entity(conn, "habit", habit_id)
            if row is None or row["deleted_at"] is not None:
                raise ValueError(f"Habit '{habit_id}' not found.")
            habit = json.loads(row["payload_json"])
            if name is not None and name.strip():
                habit["name"] = name.strip()
            if description is not None:
                habit["description"] = description.strip()
            if per_day_target is not None and per_day_target >= 1:
                habit["numberOfCompletionsPerDay"] = int(per_day_target)
            if archived is not None:
                habit["archived"] = bool(archived)
            conn.execute(
                "UPDATE entities SET payload_json = ?, updated_at = ? WHERE kind = 'habit' AND id = ?",
                (_canonical(habit), ts, habit_id),
            )
            rev = self.db.bump_revision(conn)
        return habit, rev

    def list_todos(
        self,
        status: str = "open",
        project: str | None = None,
        tag: str | None = None,
        target_date: str | None = None,
    ) -> list[dict[str, Any]]:
        snap = self.export_snapshot()
        todos = snap["todos"]
        if status == "open":
            todos = [t for t in todos if not t.get("done", False)]
        elif status == "done":
            todos = [t for t in todos if t.get("done", False)]
        if project:
            todos = [t for t in todos if t.get("project") == project]
        if tag:
            todos = [t for t in todos if tag in (t.get("tags") or [])]
        if target_date:
            dk = normalize_date_to_day_key(target_date)
            todos = [t for t in todos if t.get("date") == dk]
        return todos

    def create_todo(
        self,
        text: str,
        target_date: str | None = None,
        priority: int = 0,
        project: str = "",
        tags: list[str] | None = None,
        estimate: int | None = None,
    ) -> tuple[dict[str, Any], int]:
        if not text or not text.strip():
            raise ValueError("Todo text cannot be empty.")
        ts = now_ms()
        dk = normalize_date_to_day_key(target_date) if target_date else ""
        todo_id = str(uuid.uuid4())
        todo_obj: dict[str, Any] = {
            "id": todo_id,
            "text": text.strip(),
            "done": False,
            "date": dk,
            "minutes": None,
            "estimate": int(estimate) if estimate is not None else None,
            "priority": max(0, min(3, int(priority))),
            "photos": [],
            "tags": list(tags or []),
            "project": project,
            "steps": [],
            "paper": -1,
            "cover": "",
            "pinned": False,
            "createdAt": utc_iso(),
            "doneAt": None,
        }
        with self.db.write_transaction() as conn:
            conn.execute(
                "INSERT INTO entities(kind, id, payload_json, updated_at, deleted_at) "
                "VALUES ('todo', ?, ?, ?, NULL)",
                (todo_id, _canonical(todo_obj), ts),
            )
            rev = self.db.bump_revision(conn)
        return todo_obj, rev

    def complete_todo(self, todo_id: str, done: bool = True) -> tuple[dict[str, Any], int]:
        ts = now_ms()
        with self.db.write_transaction() as conn:
            row = self._load_entity(conn, "todo", todo_id)
            if row is None or row["deleted_at"] is not None:
                raise ValueError(f"Todo '{todo_id}' not found.")
            todo = json.loads(row["payload_json"])
            todo["done"] = bool(done)
            todo["doneAt"] = utc_iso() if done else None
            conn.execute(
                "UPDATE entities SET payload_json = ?, updated_at = ? WHERE kind = 'todo' AND id = ?",
                (_canonical(todo), ts, todo_id),
            )
            rev = self.db.bump_revision(conn)
        return todo, rev

    def update_todo(
        self,
        todo_id: str,
        text: str | None = None,
        target_date: str | None = None,
        priority: int | None = None,
        project: str | None = None,
        tags: list[str] | None = None,
    ) -> tuple[dict[str, Any], int]:
        ts = now_ms()
        with self.db.write_transaction() as conn:
            row = self._load_entity(conn, "todo", todo_id)
            if row is None or row["deleted_at"] is not None:
                raise ValueError(f"Todo '{todo_id}' not found.")
            todo = json.loads(row["payload_json"])
            if text is not None and text.strip():
                todo["text"] = text.strip()
            if target_date is not None:
                todo["date"] = (
                    normalize_date_to_day_key(target_date) if target_date.strip() else ""
                )
            if priority is not None:
                todo["priority"] = max(0, min(3, int(priority)))
            if project is not None:
                todo["project"] = project
            if tags is not None:
                todo["tags"] = list(tags)
            conn.execute(
                "UPDATE entities SET payload_json = ?, updated_at = ? WHERE kind = 'todo' AND id = ?",
                (_canonical(todo), ts, todo_id),
            )
            rev = self.db.bump_revision(conn)
        return todo, rev

    def list_notes(
        self, habit_id: str | None = None, limit: int = 30
    ) -> list[dict[str, Any]]:
        snap = self.export_snapshot()
        notes = snap["notes"]
        if habit_id:
            notes = [n for n in notes if n.get("habitId") == habit_id]
        notes.sort(key=lambda n: str(n.get("createdAt", "")), reverse=True)
        return notes[: max(1, limit)]

    def add_habit_note(
        self,
        habit_id: str,
        text: str,
        target_date: str | None = None,
        note_type: str = "note",
    ) -> tuple[dict[str, Any], int]:
        if not text or not text.strip():
            raise ValueError("Note text cannot be empty.")
        type_map = {"note": 0, "planned": 1, "completed": 2}
        t_idx = type_map.get(note_type.lower(), 0)
        dk = normalize_date_to_day_key(target_date)
        ts = now_ms()
        now_dt = datetime.now()
        note_id = str(uuid.uuid4())
        with self.db.write_transaction() as conn:
            if habit_id:
                row = self._load_entity(conn, "habit", habit_id)
                if row is None or row["deleted_at"] is not None:
                    raise ValueError(f"Habit '{habit_id}' not found.")
            note_obj: dict[str, Any] = {
                "id": note_id,
                "habitId": habit_id,
                "date": dk,
                "type": t_idx,
                "text": text.strip(),
                "minutes": now_dt.hour * 60 + now_dt.minute,
                "photos": [],
                "createdAt": utc_iso(),
            }
            conn.execute(
                "INSERT INTO entities(kind, id, payload_json, updated_at, deleted_at) "
                "VALUES ('note', ?, ?, ?, NULL)",
                (note_id, _canonical(note_obj), ts),
            )
            rev = self.db.bump_revision(conn)
        return note_obj, rev

    def list_focus_sessions(self, days: int = 14) -> list[dict[str, Any]]:
        snap = self.export_snapshot()
        cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, days))
        out: list[dict[str, Any]] = []
        for s in snap["focus"]:
            raw_start = s.get("startedAt", "")
            try:
                dt = datetime.fromisoformat(raw_start.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if dt >= cutoff:
                    out.append(s)
            except ValueError:
                out.append(s)
        out.sort(key=lambda s: str(s.get("startedAt", "")), reverse=True)
        return out

    def get_today_overview(self, target_date: str | None = None) -> dict[str, Any]:
        dk = normalize_date_to_day_key(target_date)
        parsed = parse_day_key(dk) or datetime.now().date()
        snap = self.export_snapshot()
        habits_summary: list[dict[str, Any]] = []
        for h in sorted(snap["habits"], key=lambda x: int(x.get("order", 0))):
            if h.get("archived", False):
                continue
            comp = (h.get("completions") or {}).get(dk)
            count = (
                float(comp.get("numberOfCompletions", comp.get("count", 1)))
                if isinstance(comp, dict)
                else 0.0
            )
            target = float(h.get("numberOfCompletionsPerDay", 1) or 1)
            habits_summary.append(
                {
                    "id": h["id"],
                    "name": h.get("name", ""),
                    "category": h.get("category", ""),
                    "completed": count >= target,
                    "count": count,
                    "target": target,
                    "unitLabel": h.get("unitLabel", ""),
                }
            )

        todos_for_day = [
            t
            for t in snap["todos"]
            if t.get("date") == dk or (not t.get("date") and not t.get("done", False))
        ]
        notes_for_day = [n for n in snap["notes"] if n.get("date") == dk]
        focus_for_day = [
            f
            for f in snap["focus"]
            if str(f.get("startedAt", "")).startswith(parsed.isoformat())
        ]
        return {
            "date": parsed.isoformat(),
            "dayKey": dk,
            "revision": self.db.get_revision(),
            "habits": habits_summary,
            "habitsCompletedCount": sum(1 for h in habits_summary if h["completed"]),
            "habitsTotalCount": len(habits_summary),
            "todos": todos_for_day,
            "notes": notes_for_day,
            "focusSessions": focus_for_day,
            "focusMinutesTotal": sum(
                int(f.get("seconds", 0)) // 60 for f in focus_for_day
            ),
        }
