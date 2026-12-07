# Streak Todo MCP Management Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Expand the self-hosted Streak MCP server with safe, backwards-compatible Todo search, CRUD fields, step operations, idempotency, recurrence completion, and tombstone delete/restore.

**Architecture:** Keep MCP schemas in `server/app/mcp_server.py`, put validation and Todo domain mutations in `server/app/merge.py`, and versioned persistence/idempotency storage in `server/app/db.py`. All mutations go through SQLite `BEGIN IMMEDIATE`, bump the existing global revision, make a compatible JSON backup, then publish one SSE event; no Flutter client changes are planned.

**Tech Stack:** Python 3.12+, uv, FastAPI, FastMCP, SQLite WAL, pytest/pytest-asyncio.

**Spec:** `docs/superpowers/specs/2026-12-07-todo-mcp-management-design.md`

## Global Constraints

- Keep `minutes` as local time-of-day (`HH:MM` at MCP boundary); `estimate_minutes` is the estimated duration.
- Never return local `photos` or `cover` paths through MCP; expose only `has_photos` / `has_cover`.
- Preserve `list_todos`' existing array response and defaults; add pagination metadata only through `search_todos_page`.
- Never accept caller-supplied `createdAt`, `doneAt`, sync timestamps, or repeat `stage`.
- Use existing 120-day tombstone semantics; no physical deletion in MCP tools.
- Each actual write bumps revision once, backs up once and emits one SSE event after commit; no-op and idempotent replay do none.
- Never persist MCP Bearer tokens in SQLite or logs; idempotency scope is the current single-user fixed service scope.
- Images, batch deletion, multi-user auth and model inference are out of scope.

## Review Focus

- Retries on repeated Todo completion must not complete the next occurrence — pin with same-key replay and stale-occurrence conflict tests in Task 4.
- Clearing an optional field must not be confused with omission — pin clear flags, conflicting value+clear, and `clear_date` cascading semantics in Task 2.
- Old sync snapshots must not resurrect deleted Todos; restoration must use a newer change stamp — pin merge/export tests in Task 4 and Task 5.
- An idempotency key reused with another request must not return or mutate the wrong Todo — pin request-hash conflict and concurrent create tests in Task 2.
- Local attachment paths may contain private machine/user directories — pin output redaction for get/list/search in Task 2 and Task 5.

---

### Task 1: Versioned idempotency persistence

**Files:**
- Modify: `server/app/db.py`
- Test: `server/tests/test_server.py` or `server/tests/test_todo_tools.py`

**Interfaces:**
- Produces `Database.claim_idempotency(conn, key, request_hash, response_json, now_ms) -> tuple[bool, dict | None]` (name may vary, semantics fixed): atomically reserve or return the prior response for fixed scope `default`.
- Produces `Database.prune_idempotency(conn, now_ms) -> int` and schema version 2 migration.

- [ ] **Step 1: Write failing migration and storage tests**
  - Create a v1 database using current schema, reopen through `Database`, assert `meta.schema_version == 2` and `mcp_idempotency` exists.
  - Assert a key reservation succeeds, same key/hash returns saved response, same key/different hash conflicts, expired rows prune, and no plaintext token column exists.
- [ ] **Step 2: Run focused tests and verify failure**
  - Run: `cd server && uv run pytest tests/test_todo_tools.py -k idempotency_storage -q`
  - Expected: migration/table/API assertions fail before implementation.
- [ ] **Step 3: Implement migration and atomic idempotency storage**
  - Preserve the existing `meta.schema_version` mechanism. Upgrade schema v1→v2 in a write transaction; reject unsupported future schema versions rather than silently downgrading.
  - Add `mcp_idempotency(scope TEXT, key TEXT, request_hash TEXT, response_json TEXT, created_at INTEGER, expires_at INTEGER, PRIMARY KEY(scope,key))`; use `scope='default'` for this single-user service and a minimum 30-day TTL.
  - Ensure claim and Todo creation can share one transaction so a crash cannot leave a reserved key without a created Todo.
- [ ] **Step 4: Run the focused tests**
  - Run: `cd server && uv run pytest tests/test_todo_tools.py -k idempotency_storage -q`
  - Expected: PASS, including upgrade from an existing v1 DB.

### Task 2: Todo domain validation, safe reads, create/update/search

**Files:**
- Modify: `server/app/merge.py`
- Modify: `server/app/mcp_server.py`
- Test: `server/tests/test_todo_tools.py`

**Interfaces:**
- `SyncEngine.get_todo(todo_id: str, include_deleted: bool = False) -> dict[str, Any]`
- `SyncEngine.create_todo(..., idempotency_key: str | None = None) -> tuple[dict[str, Any], int, bool]` where final bool indicates whether a write occurred.
- `SyncEngine.update_todo(todo_id: str, ..., clear_date: bool = False, clear_time: bool = False, clear_estimate: bool = False, clear_repeat: bool = False, clear_reminder: bool = False, expected_updated_at: int | None = None) -> tuple[dict[str, Any], int, bool]`.
- Existing `list_todos(...) -> list[dict]` keeps its response shape; add optional `query`, `pinned`, `limit`, `offset`. Add `search_todos_page(...) -> dict[str, Any]` returning `{items,total,limit,offset,hasMore}`.
- All MCP-facing Todo projections remove `photos` and `cover` values and add `has_photos`/`has_cover` booleans.

- [ ] **Step 1: Write failing tool/domain tests**
  - Test required/trimmed text, valid/invalid date, `HH:MM` conversion and rejection, estimate range, priority 0..3, paper -1/0..8, repeat mapping with server-managed stage, and invalid no-date time/reminder/repeat.
  - Test update omission vs explicit clear; `clear_date` clears date, time, reminder and repeat; clear+new value conflicts; empty update rejects; stale `expected_updated_at` returns conflict without mutation.
  - Test get/list/search return no `photos`/`cover` paths but accurate booleans; existing list defaults/array shape remain unchanged; search page filters, stable pagination and totals are correct.
  - Test create idempotency: same key/hash returns the original Todo and does not change revision; same key/different hash conflicts; no key preserves current behavior.
- [ ] **Step 2: Run focused tests and verify failure**
  - Run: `cd server && uv run pytest tests/test_todo_tools.py -q`
  - Expected: new methods/parameters and safe projections fail.
- [ ] **Step 3: Implement safe projections and reads**
  - Keep raw backup snapshot unchanged for device sync. Add an MCP projection helper that copies a Todo, removes `photos` and `cover`, and adds boolean presence fields; use it only for MCP responses.
  - Implement get-by-ID and tombstone-aware lookup. Never expose deleted payload in MCP output.
- [ ] **Step 4: Implement validation and create/update**
  - Validate field ranges explicitly (reject, do not clamp). Map `time: HH:MM` to native `minutes`; map repeat snake_case to native Streak keys. Keep `stage` server-owned.
  - Implement explicit clear flags and `clear_date` cascade. Avoid revision/backup/SSE for canonical no-op updates.
  - Implement create idempotency reservation and entity insert atomically in one SQLite transaction; persist the original tool result for replay.
  - Implement optional optimistic concurrency using `expected_updated_at` against entity `updated_at`.
- [ ] **Step 5: Implement backwards-compatible listing and page search**
  - Preserve old `list_todos` array and default `status='open'`; stable sort by `(createdAt,id)` before applying offset/limit.
  - `search_todos_page` uses the same filters and returns exact total and hasMore.
- [ ] **Step 6: Expose updated FastMCP schemas**
  - Add `get_todo` and `search_todos_page`; extend `list_todos`, `create_todo`, `update_todo` with optional fields. Document units, formats, null/clear behavior and field limits in tool descriptions.
  - Emit SSE and write snapshot backup exactly once only when the domain method reports changed; do not emit on idempotent replay/no-op.
- [ ] **Step 7: Run focused tests**
  - Run: `cd server && uv run pytest tests/test_todo_tools.py -q`
  - Expected: PASS for validation, compatibility, redaction, pagination, idempotency and optimistic concurrency.

### Task 3: Atomic Todo step operations

**Files:**
- Modify: `server/app/merge.py`
- Modify: `server/app/mcp_server.py`
- Test: `server/tests/test_todo_tools.py`

**Interfaces:**
- `SyncEngine.add_todo_step(todo_id: str, text: str) -> tuple[dict[str, Any], int]`
- `SyncEngine.update_todo_step(todo_id: str, step_id: str, text: str) -> tuple[dict[str, Any], int]`
- `SyncEngine.complete_todo_step(todo_id: str, step_id: str, done: bool = True) -> tuple[dict[str, Any], int, bool]`
- `SyncEngine.remove_todo_step(todo_id: str, step_id: str) -> tuple[dict[str, Any], int]`

- [ ] **Step 1: Write failing tests**
  - Assert add generates unique step ID; edit changes only target step; complete toggles done; remove deletes only target step.
  - Assert absent Todo/step and blank text return errors; completing a step already in requested state is a no-op without revision.
  - Assert a second step written by a concurrent sequential call survives the first step update.
- [ ] **Step 2: Run focused tests and verify failure**
  - Run: `cd server && uv run pytest tests/test_todo_tools.py -k step -q`
  - Expected: step methods/tools are absent.
- [ ] **Step 3: Implement atomic read-modify-write methods and MCP tools**
  - Perform each step mutation inside `BEGIN IMMEDIATE`; write full Todo JSON and updated_at only after validating the target.
  - Reuse common post-commit backup/revision/SSE handling from Task 2.
- [ ] **Step 4: Run focused tests**
  - Run: `cd server && uv run pytest tests/test_todo_tools.py -k step -q`
  - Expected: PASS.

### Task 4: Completion semantics, repeated occurrences, delete and restore

**Files:**
- Modify: `server/app/merge.py`
- Modify: `server/app/mcp_server.py`
- Test: `server/tests/test_todo_tools.py`

**Interfaces:**
- `SyncEngine.complete_todo(todo_id: str, done: bool = True) -> tuple[dict[str, Any], int, bool]` for non-repeating Todo only.
- `SyncEngine.complete_todo_occurrence(todo_id: str, occurrence_date: str, idempotency_key: str, today_date: str | None = None) -> tuple[dict[str, Any], int, bool]`.
- `SyncEngine.delete_todo(todo_id: str, confirm: bool = False) -> dict[str, Any]` returns preview on false, mutation result/revision on true.
- `SyncEngine.restore_todo(todo_id: str, confirm: bool = False) -> dict[str, Any]` returns preview on false, mutation result/revision on true.

- [ ] **Step 1: Write failing tests**
  - Non-repeat complete/reopen updates done/doneAt; repeating Todo via `complete_todo` returns actionable error.
  - `complete_todo_occurrence` requires occurrence date equal to current due date; optional `today_date` changes recurrence advancement base; atomically advances the source Todo with reset steps, creates a history Todo matching Flutter `doneRecord` fields, and returns unchanged saved result on same idempotency-key replay.
  - MCP schema exposes optional `today_date`; tests cover a server/user date boundary, stale occurrence date and missing key, all rejected without partial writes.
  - Delete preview has no mutation; confirmed delete writes tombstone and hides item from active snapshot; repeated delete is no-op.
  - Restore preview has no mutation; restore within TTL revives same payload/ID with newer updated_at; missing/expired tombstone cannot restore.
  - Older sync payload cannot resurrect the deleted Todo; newer explicit restore can.
- [ ] **Step 2: Run focused tests and verify failure**
  - Run: `cd server && uv run pytest tests/test_todo_tools.py -k 'complete or occurrence or delete or restore' -q`
  - Expected: recurrence-specific method and safe delete/restore tools are absent.
- [ ] **Step 3: Implement completion and occurrence idempotency**
  - Non-repeat completion is an idempotent state setter.
  - For repeat occurrence, transactionally verify key/date/current payload; compute next native repeat date using the explicit `occurrence_date` plus an optional `today_date` parameter (default server date) to match `Todo.nextTime(today)`. The MCP tool schema must expose `today_date` so callers can supply the user's local logical date when it differs from server UTC date.
  - Insert the completed history record with new UUID and Flutter `doneRecord` field semantics; atomically save idempotency result.
- [ ] **Step 4: Implement tombstone delete and restore**
  - Confirmation false returns a preview and performs no write. Confirmation true updates the existing entity tombstone; restore uses retained payload and a newer updated_at so normal sync merge can revive it.
  - Tool projection never returns deleted content or attachment paths.
- [ ] **Step 5: Run focused tests**
  - Run: `cd server && uv run pytest tests/test_todo_tools.py -k 'complete or occurrence or delete or restore' -q`
  - Expected: PASS including replay, stale occurrence, tombstone propagation and restore.

### Task 5: End-to-end MCP schema, backup, revision and SSE regression

**Files:**
- Modify: `server/tests/test_server.py`
- Modify: `server/tests/test_todo_tools.py`
- Modify: `server/app/mcp_server.py` only if schema verification finds omissions

**Interfaces:** Uses the public MCP Streamable HTTP endpoint `/mcp/`, separate `MCP_TOKEN`, existing sync endpoint and EventBroadcaster.

- [ ] **Step 1: Write failing end-to-end schema and event tests**
  - Call `tools/list` and assert all selected Todo tools and their `required`, nullable, default, enum and description metadata.
  - Call create/update/step/complete/delete/restore via JSON-RPC; verify response payloads, one revision and one SSE event per actual mutation, no event/revision on no-op or idempotent replay.
  - Verify generated snapshot is Streak-compatible: active todos contain updated fields and deleted map contains tombstones; no MCP response or SSE includes local `photos`/`cover` paths.
  - Verify MCP token/API token isolation remains unchanged.
- [ ] **Step 2: Run the focused integration test and verify failure**
  - Run: `cd server && uv run pytest tests/test_server.py::test_mcp_todo_management_schema_and_sync -q`
  - Expected: new tool/schema/event assertions fail before integration is complete.
- [ ] **Step 3: Implement remaining glue and fix schema drift**
  - Reuse shared post-mutation helper where appropriate, without moving writes outside the existing transaction or duplicating revision bumps.
  - Ensure JSON output sanitization is applied consistently by get/list/search/create/update/step/complete responses.
- [ ] **Step 4: Run full server validation**
  - Run: `cd server && uv run pytest -q`
  - Expected: all previous and new tests pass; no schema migration warning/errors on fresh and v1 databases.
- [ ] **Step 5: Review final diff and deployment implications**
  - Verify migration is additive and startup backup/rollback behavior is understood.
  - Confirm no client code, credentials, server `.env`, `server/data/`, `.venv/` or generated artifacts are included.
  - Summarize MCP tools/parameters and note that deployment is a separate explicit action.
