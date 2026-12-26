"""Strict camelCase protojson lifecycle hook handlers for Antigravity hooks.json."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from .config import AutopilotConfig
from .db import AutopilotDB
from .git_worktree import GitWorktreeManager
from .guards import (
    check_blast_radius,
    check_junk_read,
    check_secrets_and_destructive,
    check_silent_failure_and_anti_cheating,
    compress_command_output,
    detect_doom_loop,
    stable_args_hash,
)
from .learning import process_tool_telemetry
from .models import READ_ONLY_PHASES, TraceEvent, utc_now
from .profile_store import ProfileStore
from .watchdog import compute_backoff_seconds

_WRITE_TOOLS = frozenset({"write_to_file", "replace_file_content", "edit_file", "multi_replace_file_content"})


def _extract_file_path(args: dict[str, Any]) -> str | None:
    for key in ("TargetFile", "AbsolutePath", "file_path", "path"):
        val = args.get(key)
        if val:
            return str(val)
    return None


def _resolve_workspace(payload: dict[str, Any]) -> str:
    paths = payload.get("workspacePaths")
    if isinstance(paths, list) and paths:
        return str(Path(str(paths[0])).resolve())
    cwd = payload.get("cwd")
    if cwd:
        return str(Path(str(cwd)).resolve())
    return str(Path.cwd().resolve())


def handle_hook_event(
    payload: dict[str, Any],
    *,
    config: AutopilotConfig | None = None,
    db: AutopilotDB | None = None,
    profile_store: ProfileStore | None = None,
) -> dict[str, Any]:
    """Process one Antigravity lifecycle hook event and return strict camelCase protojson."""
    cfg = config or AutopilotConfig.load()
    store = profile_store or ProfileStore(cfg)
    database = db or AutopilotDB(cfg.db_path)

    event = str(payload.get("hookEventName") or "")
    ws = _resolve_workspace(payload)
    conv_id = str(payload.get("conversationId") or "") or None
    task = database.find_task_by_conversation(conv_id, ws) if conv_id else None

    if event == "SessionStart":
        return _handle_session_start(ws, conv_id, task, database)
    if event == "PreToolUse":
        return _handle_pre_tool(payload, ws, conv_id, task, cfg, database, store)
    if event == "PostToolUse":
        return _handle_post_tool(payload, ws, conv_id, task, cfg, database, store)
    if event == "Stop":
        return _handle_stop(payload, ws, conv_id, task, cfg, database, store)
    return {}


def _handle_session_start(
    ws: str,
    conv_id: str | None,
    task: Any,
    db: AutopilotDB,
) -> dict[str, Any]:
    project = db.get_project(ws)
    counts = db.task_status_counts(ws)
    lessons = db.search_lessons(query=task.title if task else "", workspace_path=ws, active_only=True, limit=5)

    lines = [f"[Project Autopilot] Workspace `{Path(ws).name}`"]
    if project:
        lines.append(f"Mode: `{project.mode}` | Stack: {', '.join(project.tech_stack) or 'unknown'}")
    if counts:
        summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        lines.append(f"Tasks: {summary}")
    if task:
        lines.append(f"Active task: `{task.id}` ({task.title}) | phase=`{task.phase}` | kind=`{task.kind}`")
        if task.handoff_notes:
            lines.append(f"Handoff:\n{task.handoff_notes[:600]}")
    if lessons:
        lines.append("Key active lessons:")
        for lesson in lessons:
            lines.append(f"- [{lesson.id}] {lesson.interpretation}")
    return {"injectSteps": [{"systemMessage": {"systemMessage": "\n".join(lines)}}]}


def _handle_pre_tool(
    payload: dict[str, Any],
    ws: str,
    conv_id: str | None,
    task: Any,
    cfg: AutopilotConfig,
    db: AutopilotDB,
    store: ProfileStore,
) -> dict[str, Any]:
    tc = payload.get("toolCall") or {}
    tool_name = str(tc.get("name") or "")
    args = tc.get("args") or {}

    # 1. Phase Gate: block writes during read-only phases.
    if task and task.phase in READ_ONLY_PHASES and tool_name in _WRITE_TOOLS:
        return {
            "decision": "deny",
            "reason": f"Phase Gate: task {task.id} is in read-only phase '{task.phase}'. Switch to 'implementation' before editing files.",
        }

    # 2. Secret & Destructive Guard.
    sec = check_secrets_and_destructive(tool_name, args)
    if not sec.allowed:
        store.record_trace(
            TraceEvent(
                workspace_path=ws,
                task_id=task.id if task else None,
                conversation_id=conv_id,
                event_type="guard_deny",
                tool_name=tool_name,
                error=sec.code,
            )
        )
        return {"decision": "deny", "reason": sec.reason}

    # 3. File Claim Registry conflict check.
    file_path = _extract_file_path(args)
    if file_path and tool_name in _WRITE_TOOLS:
        owner_id = (task.id if task else None) or conv_id or "session"
        conflict = db.find_file_conflict(ws, file_path, owner_id=owner_id)
        if conflict is not None:
            return {
                "decision": "deny",
                "reason": (
                    f"File Claim conflict: '{conflict.file_path}' is currently claimed by "
                    f"'{conflict.owner_id}' (task={conflict.task_id or 'n/a'}). Coordinate or wait before editing."
                ),
            }

    # 4. Junk-Read Guard.
    if tool_name == "view_file" and file_path:
        recent_reads = [
            str(ev["file_path"])
            for ev in db.recent_telemetry(ws, conversation_id=conv_id, limit=12)
            if ev.get("tool_name") == "view_file" and ev.get("file_path")
        ]
        junk = check_junk_read(file_path, recent_reads=recent_reads, guardrails=cfg.guardrails)
        if not junk.allowed:
            return {"decision": "deny", "reason": junk.reason}

    # 5. Doom-Loop pre-check before repeating a failing command.
    recent_events = db.recent_telemetry(ws, conversation_id=conv_id, limit=15)
    loop = detect_doom_loop(recent_events, guardrails=cfg.guardrails)
    if not loop.allowed and tool_name == "run_command":
        if task:
            db.update_task(
                task.id,
                status="stopped",
                stop_reason="DOOM_LOOP_DETECTED",
                stopped_at=utc_now(),
                last_error=loop.reason,
            )
        return {"decision": "deny", "reason": loop.reason}

    return {"decision": "allow"}


def _handle_post_tool(
    payload: dict[str, Any],
    ws: str,
    conv_id: str | None,
    task: Any,
    cfg: AutopilotConfig,
    db: AutopilotDB,
    store: ProfileStore,
) -> dict[str, Any]:
    tc = payload.get("toolCall") or {}
    tool_name = str(tc.get("name") or "")
    args = tc.get("args") or {}
    error_text = str(payload.get("error") or "").strip() or None
    raw_result = payload.get("result")
    cmd_line = str(args.get("CommandLine") or args.get("command") or "") or None
    file_path = _extract_file_path(args)

    out: dict[str, Any] = {}
    raw_chars = len(raw_result) if isinstance(raw_result, str) else 0
    compressed_chars = raw_chars

    if isinstance(raw_result, str) and tool_name == "run_command":
        comp = compress_command_output(raw_result, logs_dir=cfg.logs_dir, guardrails=cfg.guardrails, tag="hook")
        if comp.compressed:
            out["overwriteResult"] = comp.text
            compressed_chars = comp.compressed_chars

    db.record_telemetry(
        workspace_path=ws,
        tool_name=tool_name,
        conversation_id=conv_id,
        task_id=task.id if task else None,
        args_hash=stable_args_hash(tool_name, args),
        command_line=cmd_line,
        file_path=file_path,
        error_text=error_text,
        is_error=error_text is not None,
        chars_raw=raw_chars,
        chars_compressed=compressed_chars,
    )

    if task:
        db.update_task(task.id, heartbeat_at=utc_now())

    saved_chars = max(0, raw_chars - compressed_chars)
    store.record_trace(
        TraceEvent(
            workspace_path=ws,
            task_id=task.id if task else None,
            conversation_id=conv_id,
            event_type="post_tool",
            tool_name=tool_name,
            phase=task.phase if task else None,
            error=error_text,
            chars_saved=saved_chars,
            tokens_saved_est=saved_chars // 4,
        )
    )

    process_tool_telemetry(
        workspace_path=ws,
        tool_name=tool_name,
        command_line=cmd_line,
        file_path=file_path,
        error_text=error_text,
        is_error=error_text is not None,
        db=db,
        profile_store=store,
    )
    return out


def _handle_stop(
    payload: dict[str, Any],
    ws: str,
    conv_id: str | None,
    task: Any,
    cfg: AutopilotConfig,
    db: AutopilotDB,
    store: ProfileStore,
) -> dict[str, Any]:
    reason = str(payload.get("terminationReason") or "").upper()
    continuation_active = bool(payload.get("continuationActive", False))
    fully_idle = bool(payload.get("fullyIdle", True))
    err_msg = str(payload.get("error") or "").strip() or None
    now = utc_now()

    if task is None:
        return {}

    # 1. Never auto-resume manually canceled sessions.
    if reason == "USER_CANCELED":
        db.update_task(
            task.id,
            status="paused_by_user",
            stop_reason="USER_CANCELED",
            stopped_at=now,
            next_retry_at=None,
        )
        return {}

    # 2. Wait if child subagents / background tasks are still active.
    if not fully_idle and not continuation_active:
        return {"decision": "continue", "reason": "Background tasks or subagents are still running. Wait until idle before finishing."}

    # 3. Check recoverable stop reasons (limits / runtime errors).
    if reason in ("MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS", "MAX_TOKEN_BUDGET_EXCEEDED", "ERROR"):
        git = GitWorktreeManager(task.worktree_path or ws)
        checkpoint_sha = task.last_checkpoint_sha
        try:
            if git.is_git_repo() and git.current_branch() not in ("main", "master"):
                checkpoint_sha = git.create_wip_checkpoint(task.id)
        except RuntimeError:
            pass
        backoff = compute_backoff_seconds(
            task.retry_count,
            cfg.guardrails.base_backoff_seconds,
            cfg.guardrails.max_backoff_seconds,
        )
        db.update_task(
            task.id,
            status="stopped",
            stop_reason=reason,
            last_error=err_msg,
            stopped_at=now,
            last_checkpoint_sha=checkpoint_sha,
            next_retry_at=now + timedelta(seconds=backoff),
        )
        return {}

    # 4. Normal completion: run quality checks (Blast-Radius & Silent Failure / Anti-Cheating).
    if reason == "NO_TOOL_CALL" and task.status == "running":
        git = GitWorktreeManager(task.worktree_path or ws)
        diff = git.diff_stats()
        recent = db.recent_telemetry(ws, conversation_id=conv_id, limit=10)
        last_cmd = next((ev for ev in recent if ev.get("tool_name") == "run_command"), None)

        blast = check_blast_radius(diff, guardrails=cfg.guardrails)
        if not blast.allowed:
            db.update_task(task.id, status="needs_human", stop_reason="BLAST_RADIUS_EXCEEDED", last_error=blast.reason)
            return {}

        last_err_text = str(last_cmd.get("error_text") or "") if last_cmd else ""
        silent = check_silent_failure_and_anti_cheating(diff, last_test_output=last_err_text)
        if not silent.allowed and not continuation_active:
            return {"decision": "continue", "reason": silent.reason}

        if task.verification_command and (not last_cmd or last_cmd.get("is_error")) and not continuation_active:
            return {
                "decision": "continue",
                "reason": (
                    f"Run verification command `{task.verification_command}` and confirm exit 0 "
                    f"before closing task {task.id}."
                ),
            }

        db.release_claims(ws, task_id=task.id)
        db.update_task(task.id, status="completed", stop_reason="NO_TOOL_CALL", stopped_at=now)
        store.record_trace(
            TraceEvent(
                workspace_path=ws,
                task_id=task.id,
                conversation_id=conv_id,
                event_type="task_completed",
                phase=task.phase,
            )
        )

    return {}
