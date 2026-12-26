"""MCP Server (Python SDK v2) supporting local stdio and VPS Streamable HTTP with Bearer auth."""

from __future__ import annotations

import hmac
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from .config import AutopilotConfig
from .dashboard import export_dashboard
from .db import AutopilotDB
from .git_worktree import GitWorktreeManager
from .learning import (
    learn_from_git_history,
    scan_recent_habits,
    scan_workspace,
    sync_learned_rules,
)
from .models import AutonomyMode, LessonKind, LessonScope, ScopedLesson, TaskKind, TaskPhase, TaskRecord
from .profile_store import ProfileStore
from .remote_sync import sync_workspace_for_remote
from .watchdog import WatchdogEngine


def create_mcp_server(config: AutopilotConfig | None = None) -> MCPServer:
    """Create and configure the Project Autopilot MCPServer instance (v2 API)."""
    cfg = config or AutopilotConfig.load()
    store = ProfileStore(cfg)
    db = AutopilotDB(cfg.db_path)
    watchdog = WatchdogEngine(cfg, db, store)

    mcp = MCPServer("director")

    @mcp.tool()
    def autopilot_init_project(
        workspace_path: str,
        mode: str = "learning",
        init_git: bool = False,
    ) -> dict[str, Any]:
        """Scan workspace, create starter profile, mine Git history, and export learned rules."""
        ws = Path(workspace_path).resolve()
        git = GitWorktreeManager(ws)
        git_inited = git.init_git_repo() if init_git else False
        chosen_mode: AutonomyMode = "auto" if mode == "auto" else "learning"
        profile = scan_workspace(ws, mode=chosen_mode)
        db.upsert_project(profile)
        created_profile_files = store.ensure_starter_profile()
        git_lessons = learn_from_git_history(ws, store, db)
        rules_info = sync_learned_rules(ws, store, db, max_bytes=cfg.guardrails.max_rules_bytes)
        return {
            "project": profile.model_dump(mode="json"),
            "git_initialized": git_inited,
            "created_profile_files": created_profile_files,
            "mined_git_lessons": [l.id for l in git_lessons],
            "rules": rules_info,
        }

    @mcp.tool()
    def autopilot_status(workspace_path: str) -> dict[str, Any]:
        """Return project profile, task counts, stopped tasks, active file claims, and graduation state."""
        ws = str(Path(workspace_path).resolve())
        project = db.get_project(ws)
        stopped = [t.model_dump(mode="json") for t in db.list_tasks(ws, status="stopped")]
        claims = [c.model_dump(mode="json") for c in db.list_file_claims(ws)]
        return {
            "workspace_path": ws,
            "project": project.model_dump(mode="json") if project else None,
            "task_counts": db.task_status_counts(ws),
            "stopped_tasks": stopped,
            "active_file_claims": claims,
            "graduation": store.load_graduation().model_dump(mode="json"),
            "token_savings": db.token_savings_summary(ws),
            "active_lessons_count": len(store.load_lessons(active_only=True)),
        }

    @mcp.tool()
    def autopilot_scan_habits(workspace_path: str, transcripts: list[str] | None = None) -> list[dict[str, Any]]:
        """Safely scan Git history and optional transcript snippets (data-only) for recurring habits."""
        return scan_recent_habits(workspace_path, store, db, transcript_texts=transcripts)

    @mcp.tool()
    def autopilot_add_task(
        workspace_path: str,
        title: str,
        description: str = "",
        phase: str = "implementation",
        kind: str = "feature",
        priority: int = 100,
        pinned: bool = False,
        depends_on: list[str] | None = None,
        verification_command: str | None = None,
        acceptance_criteria: str = "",
        conversation_id: str | None = None,
        task_id: str = "",
    ) -> dict[str, Any]:
        """Add a task to the workspace DAG."""
        t_phase: TaskPhase = phase if phase in ("diagnosis", "plan", "implementation", "verification") else "implementation"  # type: ignore[assignment]
        t_kind: TaskKind = kind if kind in ("feature", "bugfix", "refactor", "chore", "research") else "feature"  # type: ignore[assignment]
        task = db.create_task(
            TaskRecord(
                id=task_id,
                workspace_path=str(Path(workspace_path).resolve()),
                title=title,
                description=description,
                phase=t_phase,
                kind=t_kind,
                priority=priority,
                pinned=pinned,
                depends_on=depends_on or [],
                verification_command=verification_command,
                acceptance_criteria=acceptance_criteria,
                conversation_id=conversation_id,
            )
        )
        return task.model_dump(mode="json")

    @mcp.tool()
    def autopilot_list_tasks(workspace_path: str, status: str | None = None) -> list[dict[str, Any]]:
        """List tasks in the workspace, optionally filtered by status."""
        tasks = db.list_tasks(workspace_path, status=status)  # type: ignore[arg-type]
        return [t.model_dump(mode="json") for t in tasks]

    @mcp.tool()
    def autopilot_pin_task(task_id: str, pinned: bool = True) -> dict[str, Any]:
        """Pin or unpin a task so it stays exempt from the 7-day unpinned focus cutoff."""
        task = db.update_task(task_id, pinned=pinned)
        return task.model_dump(mode="json")

    @mcp.tool()
    def autopilot_update_task_phase(task_id: str, phase: str) -> dict[str, Any]:
        """Transition a task phase (diagnosis, plan, implementation, verification)."""
        if phase not in ("diagnosis", "plan", "implementation", "verification"):
            raise ValueError(f"Invalid phase: {phase!r}")
        task = db.update_task(task_id, phase=phase)
        return task.model_dump(mode="json")

    @mcp.tool()
    def autopilot_create_worktree(workspace_path: str, task_id: str, base_branch: str | None = None) -> dict[str, Any]:
        """Create an isolated git worktree on autopilot/<task_id> and attach it to the task."""
        git = GitWorktreeManager(workspace_path)
        info = git.create_worktree(task_id, base_branch=base_branch)
        db.update_task(
            task_id,
            git_branch=str(info["branch"]),
            worktree_path=str(info["worktree_path"]),
            allocated_port=int(info["port"]),
        )
        return info

    @mcp.tool()
    def autopilot_claim_files(
        workspace_path: str,
        owner_id: str,
        file_paths: list[str],
        task_id: str | None = None,
    ) -> dict[str, Any]:
        """Atomically claim file ownership for parallel agents/worktrees."""
        claimed, conflicts = db.claim_files(workspace_path, owner_id, file_paths, task_id=task_id)
        return {"claimed": claimed, "conflicts": conflicts}

    @mcp.tool()
    def autopilot_release_claims(
        workspace_path: str,
        owner_id: str | None = None,
        task_id: str | None = None,
    ) -> dict[str, int]:
        """Release active file claims for an owner or task."""
        released = db.release_claims(workspace_path, owner_id=owner_id, task_id=task_id)
        return {"released": released}

    @mcp.tool()
    def autopilot_step_queue(workspace_path: str, max_tasks: int = 1) -> dict[str, Any]:
        """Run one Zero-Token Focus Gate watchdog sweep for the workspace."""
        return watchdog.tick(workspace_path=str(Path(workspace_path).resolve()), max_tasks=max_tasks)

    @mcp.tool()
    def autopilot_delegate(task_id: str) -> dict[str, Any]:
        """Immediately dispatch/resume a task even when the project is in learning mode."""
        return watchdog.delegate_task(task_id)

    @mcp.tool()
    def autopilot_review_decision(
        run_number: int,
        decision: str,
        operator_words: str = "",
        interpretation: str = "",
        lesson_kind: str | None = None,
        lesson_scope: str | None = None,
        applies_when: str = "",
        ends_when: str | None = None,
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        """Record approve / correct / skip decision for a learning-mode proposal."""
        if decision not in ("approve", "correct", "skip"):
            raise ValueError("decision must be approve, correct, or skip")
        exp_dt = datetime.fromisoformat(expires_at) if expires_at else None
        return watchdog.handle_review_decision(
            run_number=run_number,
            decision=decision,  # type: ignore[arg-type]
            operator_words=operator_words,
            interpretation=interpretation,
            lesson_kind=lesson_kind,
            lesson_scope=lesson_scope,
            applies_when=applies_when,
            ends_when=ends_when,
            expires_at=exp_dt,
        )

    @mcp.tool()
    def autopilot_record_lesson(
        lesson_id: str,
        kind: str,
        scope: str,
        operator_words: str,
        interpretation: str,
        applies_when: str,
        target: str | None = None,
        reason: str = "Recorded via MCP tool.",
        ends_when: str | None = None,
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        """Record a scoped lesson separating verbatim operator words from interpretation."""
        lesson = ScopedLesson(
            id=lesson_id,
            kind=kind,  # type: ignore[arg-type]
            scope=scope,  # type: ignore[arg-type]
            target=target,
            operator_words=operator_words,
            interpretation=interpretation,
            reason=reason,
            applies_when=applies_when,
            ends_when=ends_when,
            expires_at=datetime.fromisoformat(expires_at) if expires_at else None,
        )
        store.record_lesson(lesson)
        db.index_lesson(lesson)
        return lesson.model_dump(mode="json")

    @mcp.tool()
    def autopilot_end_lesson(lesson_id: str, evidence: str) -> dict[str, Any]:
        """End an existing lesson with observed evidence without erasing history."""
        lesson = store.end_lesson(lesson_id, evidence)
        db.index_lesson(lesson)
        return lesson.model_dump(mode="json")

    @mcp.tool()
    def autopilot_toggle_lesson(lesson_id: str, disabled: bool) -> dict[str, Any]:
        """Pause or re-enable a lesson without deleting it."""
        lesson = store.toggle_lesson(lesson_id, disabled)
        db.index_lesson(lesson)
        return lesson.model_dump(mode="json")

    @mcp.tool()
    def autopilot_search_memory(query: str, workspace_path: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
        """Full-text FTS5 search over active scoped lessons."""
        hits = db.search_lessons(query, workspace_path=workspace_path, active_only=True, limit=limit)
        return [h.model_dump(mode="json") for h in hits]

    @mcp.tool()
    def autopilot_sync_rules(workspace_path: str) -> dict[str, Any]:
        """Export active durable lessons to .agents/rules/autopilot-learned.md (<= 24 KB)."""
        return sync_learned_rules(workspace_path, store, db, max_bytes=cfg.guardrails.max_rules_bytes)

    @mcp.tool()
    def autopilot_set_mode(workspace_path: str, mode: str) -> dict[str, Any]:
        """Switch workspace mode between learning and auto."""
        if mode not in ("learning", "auto"):
            raise ValueError("mode must be 'learning' or 'auto'")
        ws = str(Path(workspace_path).resolve())
        project = db.get_project(ws) or scan_workspace(ws, mode=mode)  # type: ignore[arg-type]
        updated = db.upsert_project(project.model_copy(update={"mode": mode}))  # type: ignore[arg-type]
        return updated.model_dump(mode="json")

    @mcp.tool()
    def autopilot_export_dashboard(workspace_path: str, output_path: str | None = None) -> dict[str, str]:
        """Generate a self-contained zero-network HTML dashboard for the workspace."""
        path = export_dashboard(workspace_path, db, store, output_path=output_path)
        return {"dashboard_path": str(path)}

    @mcp.tool()
    def autopilot_sync_workspace(
        workspace_path: str,
        copy_skills: bool = True,
        copy_agents: bool = True,
    ) -> dict[str, Any]:
        """Export rules, stdlib hooks, skills, and agents into a repo for Antigravity Remote Agents."""
        return sync_workspace_for_remote(
            workspace_path,
            cfg,
            store,
            db,
            copy_skills=copy_skills,
            copy_agents=copy_agents,
        )

    return mcp


class BearerAuthASGIApp:
    """Pure ASGI wrapper enforcing Bearer auth and exposing /health while preserving lifespan."""

    def __init__(self, inner_app: Any, bearer_token: str | None = None) -> None:
        self.inner_app = inner_app
        self.bearer_token = bearer_token.strip() if bearer_token else None

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        scope_type = scope.get("type")
        if scope_type == "lifespan":
            await self.inner_app(scope, receive, send)
            return
        if scope_type != "http":
            await self.inner_app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path == "/health":
            body = json.dumps({"status": "ok"}).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        if self.bearer_token:
            headers = {k.lower(): v for k, v in scope.get("headers", [])}
            auth_val = headers.get(b"authorization", b"").decode("latin-1")
            expected = f"Bearer {self.bearer_token}"
            if not hmac.compare_digest(auth_val, expected):
                body = json.dumps({"error": "unauthorized"}).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"www-authenticate", b"Bearer"),
                            (b"content-length", str(len(body)).encode()),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return

        await self.inner_app(scope, receive, send)


def build_streamable_http_app(
    config: AutopilotConfig | None = None,
    *,
    bearer_token: str | None = None,
    allowed_hosts: list[str] | None = None,
    allowed_origins: list[str] | None = None,
    stateless_http: bool = True,
) -> BearerAuthASGIApp:
    """Build a VPS-ready ASGI Streamable HTTP MCP application with DNS-rebinding & Bearer auth."""
    mcp = create_mcp_server(config)
    hosts = allowed_hosts or ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    origins = allowed_origins or ["http://127.0.0.1:*", "http://localhost:*"]
    security = TransportSecuritySettings(
        allowed_hosts=hosts,
        allowed_origins=origins,
    )
    app = mcp.streamable_http_app(transport_security=security, stateless_http=stateless_http)
    return BearerAuthASGIApp(app, bearer_token=bearer_token)


def run_stdio(config: AutopilotConfig | None = None) -> None:
    mcp = create_mcp_server(config)
    mcp.run(transport="stdio")


def run_streamable_http(
    config: AutopilotConfig | None = None,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    bearer_token: str | None = None,
    allowed_hosts: list[str] | None = None,
    allowed_origins: list[str] | None = None,
) -> None:
    import uvicorn

    asgi_app = build_streamable_http_app(
        config,
        bearer_token=bearer_token,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
    )
    uvicorn.run(asgi_app, host=host, port=port)
