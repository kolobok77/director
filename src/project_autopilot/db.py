"""SQLite WAL + FTS5 storage layer for tasks, file claims, telemetry, and lesson search."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from .models import (
    FileClaim,
    ProjectProfile,
    ScopedLesson,
    SyncedState,
    TaskRecord,
    TaskStatus,
    utc_now,
)

_TOKEN_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9_]+")


def sanitize_fts_query(raw_query: str) -> str:
    """Convert arbitrary user or error text into a safe SQLite FTS5 MATCH expression."""
    tokens = [tok for tok in _TOKEN_RE.findall(raw_query) if len(tok) >= 2]
    if not tokens:
        return ""
    deduped = list(dict.fromkeys(tokens))[:16]
    return " OR ".join(f'"{tok}"' for tok in deduped)


def _dt_to_iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _iso_to_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value)


class AutopilotDB:
    """Thread-safe SQLite WAL database backing Project Autopilot."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    workspace_path TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    tech_stack_json TEXT NOT NULL DEFAULT '[]',
                    test_command TEXT,
                    lint_command TEXT,
                    build_command TEXT,
                    mode TEXT NOT NULL DEFAULT 'learning',
                    autonomy_enabled INTEGER NOT NULL DEFAULT 1,
                    last_learned_commit TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    workspace_path TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    phase TEXT NOT NULL DEFAULT 'implementation',
                    kind TEXT NOT NULL DEFAULT 'feature',
                    priority INTEGER NOT NULL DEFAULT 100,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    depends_on_json TEXT NOT NULL DEFAULT '[]',
                    acceptance_criteria TEXT NOT NULL DEFAULT '',
                    verification_command TEXT,
                    conversation_id TEXT,
                    parent_conversation_id TEXT,
                    git_branch TEXT,
                    worktree_path TEXT,
                    allocated_port INTEGER,
                    last_checkpoint_sha TEXT,
                    stop_reason TEXT,
                    last_error TEXT,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    max_retries INTEGER NOT NULL DEFAULT 3,
                    next_retry_at TEXT,
                    heartbeat_at TEXT,
                    stopped_at TEXT,
                    last_user_input_at TEXT,
                    active_subagents INTEGER NOT NULL DEFAULT 0,
                    handoff_notes TEXT NOT NULL DEFAULT '',
                    proposed_action TEXT,
                    proposed_verdict TEXT,
                    last_review_run INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_tasks_workspace_status
                    ON tasks(workspace_path, status);

                CREATE TABLE IF NOT EXISTS file_claims (
                    workspace_path TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    task_id TEXT,
                    claimed_at TEXT NOT NULL,
                    expires_at TEXT,
                    PRIMARY KEY (workspace_path, file_path)
                );

                CREATE TABLE IF NOT EXISTS lessons (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    target TEXT,
                    operator_words TEXT NOT NULL,
                    interpretation TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    applies_when TEXT NOT NULL,
                    ends_when TEXT,
                    expires_at TEXT,
                    disabled INTEGER NOT NULL DEFAULT 0,
                    auto_discovered INTEGER NOT NULL DEFAULT 0,
                    ended_at TEXT,
                    ended_evidence TEXT,
                    confidence REAL NOT NULL DEFAULT 0.85,
                    hit_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS lessons_fts USING fts5(
                    lesson_id UNINDEXED,
                    title,
                    operator_words,
                    interpretation,
                    applies_when,
                    target
                );

                CREATE TABLE IF NOT EXISTS telemetry_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workspace_path TEXT NOT NULL,
                    conversation_id TEXT,
                    task_id TEXT,
                    tool_name TEXT NOT NULL,
                    args_hash TEXT,
                    command_line TEXT,
                    file_path TEXT,
                    error_text TEXT,
                    is_error INTEGER NOT NULL DEFAULT 0,
                    chars_raw INTEGER NOT NULL DEFAULT 0,
                    chars_compressed INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS task_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    workspace_path TEXT NOT NULL,
                    runner TEXT NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kv_state (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    # ------------------------------------------------------------------ Projects
    def upsert_project(self, project: ProjectProfile) -> ProjectProfile:
        now = utc_now()
        updated = project.model_copy(update={"updated_at": now})
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO projects (
                    workspace_path, name, tech_stack_json, test_command, lint_command,
                    build_command, mode, autonomy_enabled, last_learned_commit, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(workspace_path) DO UPDATE SET
                    name=excluded.name,
                    tech_stack_json=excluded.tech_stack_json,
                    test_command=excluded.test_command,
                    lint_command=excluded.lint_command,
                    build_command=excluded.build_command,
                    mode=excluded.mode,
                    autonomy_enabled=excluded.autonomy_enabled,
                    last_learned_commit=excluded.last_learned_commit,
                    updated_at=excluded.updated_at
                """,
                (
                    updated.workspace_path,
                    updated.name,
                    json.dumps(updated.tech_stack, ensure_ascii=False),
                    updated.test_command,
                    updated.lint_command,
                    updated.build_command,
                    updated.mode,
                    int(updated.autonomy_enabled),
                    updated.last_learned_commit,
                    _dt_to_iso(updated.created_at),
                    _dt_to_iso(updated.updated_at),
                ),
            )
        return updated

    def get_project(self, workspace_path: str) -> ProjectProfile | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE workspace_path = ?",
                (str(Path(workspace_path).resolve()),),
            ).fetchone()
        if row is None:
            return None
        return ProjectProfile(
            workspace_path=row["workspace_path"],
            name=row["name"],
            tech_stack=json.loads(row["tech_stack_json"]),
            test_command=row["test_command"],
            lint_command=row["lint_command"],
            build_command=row["build_command"],
            mode=row["mode"],
            autonomy_enabled=bool(row["autonomy_enabled"]),
            last_learned_commit=row["last_learned_commit"],
            created_at=_iso_to_dt(row["created_at"]) or utc_now(),
            updated_at=_iso_to_dt(row["updated_at"]) or utc_now(),
        )

    # ------------------------------------------------------------------ Tasks
    def _row_to_task(self, row: sqlite3.Row) -> TaskRecord:
        return TaskRecord(
            id=row["id"],
            workspace_path=row["workspace_path"],
            title=row["title"],
            description=row["description"],
            status=row["status"],
            phase=row["phase"],
            kind=row["kind"],
            priority=row["priority"],
            pinned=bool(row["pinned"]),
            depends_on=json.loads(row["depends_on_json"]),
            acceptance_criteria=row["acceptance_criteria"],
            verification_command=row["verification_command"],
            conversation_id=row["conversation_id"],
            parent_conversation_id=row["parent_conversation_id"],
            git_branch=row["git_branch"],
            worktree_path=row["worktree_path"],
            allocated_port=row["allocated_port"],
            last_checkpoint_sha=row["last_checkpoint_sha"],
            stop_reason=row["stop_reason"],
            last_error=row["last_error"],
            retry_count=row["retry_count"],
            max_retries=row["max_retries"],
            next_retry_at=_iso_to_dt(row["next_retry_at"]),
            heartbeat_at=_iso_to_dt(row["heartbeat_at"]),
            stopped_at=_iso_to_dt(row["stopped_at"]),
            last_user_input_at=_iso_to_dt(row["last_user_input_at"]),
            active_subagents=row["active_subagents"],
            handoff_notes=row["handoff_notes"],
            proposed_action=row["proposed_action"],
            proposed_verdict=row["proposed_verdict"],
            last_review_run=row["last_review_run"],
            created_at=_iso_to_dt(row["created_at"]) or utc_now(),
            updated_at=_iso_to_dt(row["updated_at"]) or utc_now(),
        )

    def create_task(self, task: TaskRecord) -> TaskRecord:
        tid = task.id or f"task-{uuid.uuid4().hex[:8]}"
        now = utc_now()
        ws = str(Path(task.workspace_path).resolve())
        rec = task.model_copy(update={"id": tid, "workspace_path": ws, "created_at": now, "updated_at": now})
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO tasks (
                    id, workspace_path, title, description, status, phase, kind, priority,
                    pinned, depends_on_json, acceptance_criteria, verification_command,
                    conversation_id, parent_conversation_id, git_branch, worktree_path,
                    allocated_port, last_checkpoint_sha, stop_reason, last_error,
                    retry_count, max_retries, next_retry_at, heartbeat_at, stopped_at,
                    last_user_input_at, active_subagents, handoff_notes, proposed_action,
                    proposed_verdict, last_review_run, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.id, rec.workspace_path, rec.title, rec.description, rec.status, rec.phase,
                    rec.kind, rec.priority, int(rec.pinned), json.dumps(rec.depends_on),
                    rec.acceptance_criteria, rec.verification_command, rec.conversation_id,
                    rec.parent_conversation_id, rec.git_branch, rec.worktree_path,
                    rec.allocated_port, rec.last_checkpoint_sha, rec.stop_reason, rec.last_error,
                    rec.retry_count, rec.max_retries, _dt_to_iso(rec.next_retry_at),
                    _dt_to_iso(rec.heartbeat_at), _dt_to_iso(rec.stopped_at),
                    _dt_to_iso(rec.last_user_input_at), rec.active_subagents, rec.handoff_notes,
                    rec.proposed_action, rec.proposed_verdict, rec.last_review_run,
                    _dt_to_iso(rec.created_at), _dt_to_iso(rec.updated_at),
                ),
            )
        return rec

    def get_task(self, task_id: str) -> TaskRecord | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._row_to_task(row) if row else None

    def find_task_by_conversation(self, conversation_id: str, workspace_path: str | None = None) -> TaskRecord | None:
        with self.connect() as conn:
            if workspace_path:
                ws = str(Path(workspace_path).resolve())
                row = conn.execute(
                    "SELECT * FROM tasks WHERE conversation_id = ? AND workspace_path = ? ORDER BY updated_at DESC LIMIT 1",
                    (conversation_id, ws),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM tasks WHERE conversation_id = ? ORDER BY updated_at DESC LIMIT 1",
                    (conversation_id,),
                ).fetchone()
        return self._row_to_task(row) if row else None

    def update_task(self, task_id: str, **updates: Any) -> TaskRecord:
        existing = self.get_task(task_id)
        if existing is None:
            raise KeyError(f"Task {task_id!r} not found")
        updates["updated_at"] = utc_now()
        updated = existing.model_copy(update=updates)
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE tasks SET
                    title=?, description=?, status=?, phase=?, kind=?, priority=?, pinned=?,
                    depends_on_json=?, acceptance_criteria=?, verification_command=?,
                    conversation_id=?, parent_conversation_id=?, git_branch=?, worktree_path=?,
                    allocated_port=?, last_checkpoint_sha=?, stop_reason=?, last_error=?,
                    retry_count=?, max_retries=?, next_retry_at=?, heartbeat_at=?, stopped_at=?,
                    last_user_input_at=?, active_subagents=?, handoff_notes=?, proposed_action=?,
                    proposed_verdict=?, last_review_run=?, updated_at=?
                WHERE id=?
                """,
                (
                    updated.title, updated.description, updated.status, updated.phase,
                    updated.kind, updated.priority, int(updated.pinned), json.dumps(updated.depends_on),
                    updated.acceptance_criteria, updated.verification_command, updated.conversation_id,
                    updated.parent_conversation_id, updated.git_branch, updated.worktree_path,
                    updated.allocated_port, updated.last_checkpoint_sha, updated.stop_reason,
                    updated.last_error, updated.retry_count, updated.max_retries,
                    _dt_to_iso(updated.next_retry_at), _dt_to_iso(updated.heartbeat_at),
                    _dt_to_iso(updated.stopped_at), _dt_to_iso(updated.last_user_input_at),
                    updated.active_subagents, updated.handoff_notes, updated.proposed_action,
                    updated.proposed_verdict, updated.last_review_run, _dt_to_iso(updated.updated_at),
                    updated.id,
                ),
            )
        return updated

    def list_tasks(
        self,
        workspace_path: str | None = None,
        status: TaskStatus | None = None,
    ) -> list[TaskRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if workspace_path:
            clauses.append("workspace_path = ?")
            params.append(str(Path(workspace_path).resolve()))
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM tasks {where} ORDER BY priority DESC, created_at ASC",
                tuple(params),
            ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def get_ready_pending_tasks(self, workspace_path: str | None = None) -> list[TaskRecord]:
        """Return pending tasks whose DAG dependencies are all completed."""
        all_tasks = self.list_tasks(workspace_path=workspace_path)
        done_ids = {t.id for t in all_tasks if t.status == "completed"}
        return [
            t
            for t in all_tasks
            if t.status == "pending" and all(dep in done_ids for dep in t.depends_on)
        ]

    def claim_task_for_run(self, task_id: str, expected_statuses: tuple[str, ...]) -> bool:
        """Atomically transition a task into 'running' to avoid duplicate dispatch."""
        placeholders = ",".join("?" for _ in expected_statuses)
        now_iso = _dt_to_iso(utc_now())
        with self.connect() as conn:
            cursor = conn.execute(
                f"""
                UPDATE tasks
                SET status = 'running', heartbeat_at = ?, updated_at = ?
                WHERE id = ? AND status IN ({placeholders})
                """,
                (now_iso, now_iso, task_id, *expected_statuses),
            )
            return cursor.rowcount == 1

    def record_task_run(
        self,
        task_id: str,
        workspace_path: str,
        runner: str,
        status: str,
        message: str = "",
        error: str | None = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO task_runs (task_id, workspace_path, runner, status, message, error, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (task_id, str(Path(workspace_path).resolve()), runner, status, message, error, _dt_to_iso(utc_now())),
            )

    def task_status_counts(self, workspace_path: str | None = None) -> dict[str, int]:
        counts: dict[str, int] = {}
        for t in self.list_tasks(workspace_path=workspace_path):
            counts[t.status] = counts.get(t.status, 0) + 1
        return counts

    # ------------------------------------------------------------------ File Claims
    def claim_files(
        self,
        workspace_path: str,
        owner_id: str,
        file_paths: list[str],
        task_id: str | None = None,
        ttl_seconds: int = 3600,
    ) -> tuple[list[str], list[dict[str, str]]]:
        """Claim files atomically; returns (claimed, conflicts)."""
        ws = str(Path(workspace_path).resolve())
        now = utc_now()
        exp = now + timedelta(seconds=ttl_seconds) if ttl_seconds > 0 else None
        claimed: list[str] = []
        conflicts: list[dict[str, str]] = []
        with self.connect() as conn:
            conn.execute(
                "DELETE FROM file_claims WHERE workspace_path = ? AND expires_at IS NOT NULL AND expires_at <= ?",
                (ws, _dt_to_iso(now)),
            )
            for raw_path in file_paths:
                norm = _normalize_rel_path(ws, raw_path)
                row = conn.execute(
                    "SELECT owner_id, task_id FROM file_claims WHERE workspace_path = ? AND file_path = ?",
                    (ws, norm),
                ).fetchone()
                if row and row["owner_id"] != owner_id:
                    conflicts.append(
                        {"file_path": norm, "owner_id": row["owner_id"], "task_id": row["task_id"] or ""}
                    )
                    continue
                conn.execute(
                    """
                    INSERT INTO file_claims (workspace_path, file_path, owner_id, task_id, claimed_at, expires_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(workspace_path, file_path) DO UPDATE SET
                        owner_id=excluded.owner_id,
                        task_id=excluded.task_id,
                        claimed_at=excluded.claimed_at,
                        expires_at=excluded.expires_at
                    """,
                    (ws, norm, owner_id, task_id, _dt_to_iso(now), _dt_to_iso(exp)),
                )
                claimed.append(norm)
        return claimed, conflicts

    def release_claims(
        self,
        workspace_path: str,
        owner_id: str | None = None,
        task_id: str | None = None,
        file_paths: list[str] | None = None,
    ) -> int:
        ws = str(Path(workspace_path).resolve())
        clauses = ["workspace_path = ?"]
        params: list[Any] = [ws]
        if owner_id:
            clauses.append("owner_id = ?")
            params.append(owner_id)
        if task_id:
            clauses.append("task_id = ?")
            params.append(task_id)
        if file_paths:
            norms = [_normalize_rel_path(ws, p) for p in file_paths]
            placeholders = ",".join("?" for _ in norms)
            clauses.append(f"file_path IN ({placeholders})")
            params.extend(norms)
        with self.connect() as conn:
            cursor = conn.execute(f"DELETE FROM file_claims WHERE {' AND '.join(clauses)}", tuple(params))
            return cursor.rowcount

    def find_file_conflict(self, workspace_path: str, file_path: str, owner_id: str) -> FileClaim | None:
        ws = str(Path(workspace_path).resolve())
        norm = _normalize_rel_path(ws, file_path)
        now_iso = _dt_to_iso(utc_now())
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM file_claims
                WHERE workspace_path = ? AND file_path = ?
                  AND (expires_at IS NULL OR expires_at > ?)
                """,
                (ws, norm, now_iso),
            ).fetchone()
        if row is None or row["owner_id"] == owner_id:
            return None
        return FileClaim(
            workspace_path=row["workspace_path"],
            file_path=row["file_path"],
            owner_id=row["owner_id"],
            task_id=row["task_id"],
            claimed_at=_iso_to_dt(row["claimed_at"]) or utc_now(),
            expires_at=_iso_to_dt(row["expires_at"]),
        )

    def list_file_claims(self, workspace_path: str | None = None) -> list[FileClaim]:
        now_iso = _dt_to_iso(utc_now())
        with self.connect() as conn:
            if workspace_path:
                ws = str(Path(workspace_path).resolve())
                rows = conn.execute(
                    """
                    SELECT * FROM file_claims
                    WHERE workspace_path = ? AND (expires_at IS NULL OR expires_at > ?)
                    ORDER BY file_path ASC
                    """,
                    (ws, now_iso),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM file_claims WHERE expires_at IS NULL OR expires_at > ? ORDER BY file_path ASC",
                    (now_iso,),
                ).fetchall()
        return [
            FileClaim(
                workspace_path=r["workspace_path"],
                file_path=r["file_path"],
                owner_id=r["owner_id"],
                task_id=r["task_id"],
                claimed_at=_iso_to_dt(r["claimed_at"]) or utc_now(),
                expires_at=_iso_to_dt(r["expires_at"]),
            )
            for r in rows
        ]

    # ------------------------------------------------------------------ Lessons + FTS5
    def index_lesson(self, lesson: ScopedLesson) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO lessons (
                    id, kind, scope, target, operator_words, interpretation, reason,
                    applies_when, ends_when, expires_at, disabled, auto_discovered,
                    ended_at, ended_evidence, confidence, hit_count, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    disabled=excluded.disabled,
                    ended_at=excluded.ended_at,
                    ended_evidence=excluded.ended_evidence,
                    confidence=excluded.confidence,
                    hit_count=excluded.hit_count
                """,
                (
                    lesson.id, lesson.kind, lesson.scope, lesson.target,
                    lesson.operator_words, lesson.interpretation, lesson.reason,
                    lesson.applies_when, lesson.ends_when, _dt_to_iso(lesson.expires_at),
                    int(lesson.disabled), int(lesson.auto_discovered),
                    _dt_to_iso(lesson.ended_at), lesson.ended_evidence,
                    lesson.confidence, lesson.hit_count, _dt_to_iso(lesson.created_at),
                ),
            )
            conn.execute("DELETE FROM lessons_fts WHERE lesson_id = ?", (lesson.id,))
            conn.execute(
                """
                INSERT INTO lessons_fts (lesson_id, title, operator_words, interpretation, applies_when, target)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    lesson.id,
                    lesson.kind,
                    lesson.operator_words,
                    lesson.interpretation,
                    lesson.applies_when,
                    lesson.target or "",
                ),
            )

    def rebuild_lessons_index(self, lessons: list[ScopedLesson]) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM lessons")
            conn.execute("DELETE FROM lessons_fts")
        for lesson in lessons:
            self.index_lesson(lesson)

    def search_lessons(
        self,
        query: str,
        workspace_path: str | None = None,
        active_only: bool = True,
        limit: int = 10,
        now: datetime | None = None,
    ) -> list[ScopedLesson]:
        fts_query = sanitize_fts_query(query)
        ref = now or utc_now()
        with self.connect() as conn:
            if fts_query:
                rows = conn.execute(
                    """
                    SELECT l.* FROM lessons_fts f
                    JOIN lessons l ON l.id = f.lesson_id
                    WHERE lessons_fts MATCH ?
                    ORDER BY bm25(lessons_fts)
                    LIMIT ?
                    """,
                    (fts_query, limit * 3),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM lessons ORDER BY confidence DESC, hit_count DESC, created_at DESC LIMIT ?",
                    (limit * 3,),
                ).fetchall()

        results: list[ScopedLesson] = []
        ws_norm = str(Path(workspace_path).resolve()) if workspace_path else None
        for r in rows:
            lesson = ScopedLesson(
                id=r["id"],
                kind=r["kind"],
                scope=r["scope"],
                target=r["target"],
                operator_words=r["operator_words"],
                interpretation=r["interpretation"],
                reason=r["reason"],
                applies_when=r["applies_when"],
                ends_when=r["ends_when"],
                expires_at=_iso_to_dt(r["expires_at"]),
                disabled=bool(r["disabled"]),
                auto_discovered=bool(r["auto_discovered"]),
                ended_at=_iso_to_dt(r["ended_at"]),
                ended_evidence=r["ended_evidence"],
                confidence=r["confidence"],
                hit_count=r["hit_count"],
                created_at=_iso_to_dt(r["created_at"]) or utc_now(),
            )
            if active_only and not lesson.is_active(ref):
                continue
            if ws_norm and lesson.scope == "project" and lesson.target:
                target_resolved = str(Path(lesson.target).resolve()) if lesson.target.startswith("/") else lesson.target
                if target_resolved not in (ws_norm, Path(ws_norm).name):
                    continue
            results.append(lesson)
            if len(results) >= limit:
                break
        return results

    # ------------------------------------------------------------------ Telemetry
    def record_telemetry(
        self,
        workspace_path: str,
        tool_name: str,
        conversation_id: str | None = None,
        task_id: str | None = None,
        args_hash: str | None = None,
        command_line: str | None = None,
        file_path: str | None = None,
        error_text: str | None = None,
        is_error: bool = False,
        chars_raw: int = 0,
        chars_compressed: int = 0,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO telemetry_events (
                    workspace_path, conversation_id, task_id, tool_name, args_hash,
                    command_line, file_path, error_text, is_error,
                    chars_raw, chars_compressed, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(Path(workspace_path).resolve()),
                    conversation_id,
                    task_id,
                    tool_name,
                    args_hash,
                    command_line,
                    file_path,
                    error_text,
                    int(is_error),
                    chars_raw,
                    chars_compressed,
                    _dt_to_iso(utc_now()),
                ),
            )

    def recent_telemetry(
        self,
        workspace_path: str,
        conversation_id: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        ws = str(Path(workspace_path).resolve())
        with self.connect() as conn:
            if conversation_id:
                rows = conn.execute(
                    """
                    SELECT * FROM telemetry_events
                    WHERE workspace_path = ? AND conversation_id = ?
                    ORDER BY id DESC LIMIT ?
                    """,
                    (ws, conversation_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM telemetry_events WHERE workspace_path = ? ORDER BY id DESC LIMIT ?",
                    (ws, limit),
                ).fetchall()
        return [dict(r) for r in rows]

    def token_savings_summary(self, workspace_path: str | None = None) -> dict[str, int]:
        with self.connect() as conn:
            if workspace_path:
                ws = str(Path(workspace_path).resolve())
                row = conn.execute(
                    """
                    SELECT
                        COALESCE(SUM(chars_raw), 0) AS raw_chars,
                        COALESCE(SUM(chars_compressed), 0) AS compressed_chars,
                        COUNT(*) AS events
                    FROM telemetry_events WHERE workspace_path = ?
                    """,
                    (ws,),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT
                        COALESCE(SUM(chars_raw), 0) AS raw_chars,
                        COALESCE(SUM(chars_compressed), 0) AS compressed_chars,
                        COUNT(*) AS events
                    FROM telemetry_events
                    """
                ).fetchone()
        raw_chars = int(row["raw_chars"])
        comp_chars = int(row["compressed_chars"])
        saved_chars = max(0, raw_chars - comp_chars)
        return {
            "events": int(row["events"]),
            "raw_chars": raw_chars,
            "compressed_chars": comp_chars,
            "saved_chars": saved_chars,
            "estimated_tokens_saved": saved_chars // 4,
        }

    # ------------------------------------------------------------------ KV / SyncedState
    def get_kv(self, key: str, default: Any = None) -> Any:
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM kv_state WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value_json"]) if row else default

    def set_kv(self, key: str, value: Any) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO kv_state (key, value_json, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
                """,
                (key, json.dumps(value, ensure_ascii=False), _dt_to_iso(utc_now())),
            )

    def load_seen_map(self) -> dict[str, float]:
        raw = self.get_kv("focus_seen", {})
        return {str(k): float(v) for k, v in raw.items()} if isinstance(raw, dict) else {}

    def save_seen_map(self, seen: dict[str, float]) -> None:
        self.set_kv("focus_seen", seen)

    def load_synced_state(self, conversation_id: str) -> SyncedState | None:
        raw = self.get_kv(f"synced:{conversation_id}")
        return SyncedState.model_validate(raw) if raw else None

    def save_synced_state(self, state: SyncedState) -> None:
        self.set_kv(f"synced:{state.conversation_id}", state.model_dump(mode="json"))


def _normalize_rel_path(workspace_path: str, raw_path: str) -> str:
    ws = Path(workspace_path).resolve()
    p = Path(raw_path)
    if p.is_absolute():
        try:
            return str(p.resolve().relative_to(ws))
        except ValueError:
            return str(p.resolve())
    return str((ws / p).resolve().relative_to(ws)) if (ws / p).resolve().is_relative_to(ws) else raw_path
