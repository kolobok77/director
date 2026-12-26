"""Cache-friendly delta prompt sync and Structured Handoff builder (adapted from Director prompt.ts)."""

from __future__ import annotations

import hashlib
import json

from .config import GuardrailConfig
from .models import AutonomyMode, ScopedLesson, SyncedState, TaskRecord, utc_now

NEW_SESSION_BANNER = (
    "[Project Autopilot] Taking over from a previous session. "
    "Use the structured handoff and delta notes below; do not re-read full historical logs unless needed."
)


def short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def lesson_hashes(lessons: list[ScopedLesson]) -> dict[str, str]:
    out: dict[str, str] = {}
    for lesson in lessons:
        payload = json.dumps(
            {
                "kind": lesson.kind,
                "scope": lesson.scope,
                "target": lesson.target,
                "words": lesson.operator_words,
                "interp": lesson.interpretation,
                "applies": lesson.applies_when,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        out[lesson.id] = short_hash(payload)
    return out


def lessons_delta(current: list[ScopedLesson], prev_hashes: dict[str, str] | None) -> str:
    """Return compact hash delta (+ added, ~ updated, - removed) against previous synced state."""
    curr_map = {lesson.id: lesson for lesson in current}
    curr_hashes = lesson_hashes(current)
    if prev_hashes is None:
        if not current:
            return ""
        lines = ["Active lessons:"]
        for lesson in current:
            scope = f"{lesson.scope}:{lesson.target}" if lesson.target else lesson.scope
            lines.append(f"+ [{lesson.id}] ({scope}) {lesson.interpretation}")
        return "\n".join(lines)

    lines: list[str] = []
    for lid, h in curr_hashes.items():
        lesson = curr_map[lid]
        scope = f"{lesson.scope}:{lesson.target}" if lesson.target else lesson.scope
        if lid not in prev_hashes:
            lines.append(f"+ [{lid}] ({scope}) {lesson.interpretation}")
        elif prev_hashes[lid] != h:
            lines.append(f"~ [{lid}] ({scope}) {lesson.interpretation}")
    for lid in prev_hashes:
        if lid not in curr_hashes:
            lines.append(f"- [{lid}] removed/ended")
    return "\n".join(lines)


def build_structured_handoff(
    task: TaskRecord,
    *,
    done: str = "",
    verified: str = "",
    next_step: str = "",
    blockers: str = "",
    git_summary: str = "",
) -> str:
    """Format a compact checkpoint handoff to cut restart token usage."""
    parts = [
        f"## Handoff: {task.id} — {task.title}",
        f"- **Status:** `{task.status}` | **Phase:** `{task.phase}` | **Kind:** `{task.kind}`",
        f"- **Stop reason:** `{task.stop_reason or 'n/a'}` | **Retries:** `{task.retry_count}/{task.max_retries}`",
    ]
    if task.git_branch:
        parts.append(f"- **Branch:** `{task.git_branch}` (checkpoint `{task.last_checkpoint_sha or 'none'}`)")
    if task.worktree_path:
        parts.append(f"- **Worktree:** `{task.worktree_path}`")
    if done:
        parts.append(f"- **Done:** {done.strip()}")
    if verified:
        parts.append(f"- **Verified:** {verified.strip()}")
    if next_step:
        parts.append(f"- **Next step:** {next_step.strip()}")
    if blockers:
        parts.append(f"- **Blockers:** {blockers.strip()}")
    if task.last_error:
        parts.append(f"- **Last error:** {task.last_error.strip()[:400]}")
    if git_summary:
        parts.append(f"- **Git status:** {git_summary.strip()[:300]}")
    return "\n".join(parts) + "\n"


def build_cache_friendly_ping(
    *,
    conversation_id: str,
    mode: AutonomyMode,
    focus_key: str,
    task: TaskRecord,
    lessons: list[ScopedLesson],
    prev: SyncedState | None,
    guardrails: GuardrailConfig | None = None,
    new_session: bool = False,
    git_summary: str = "",
) -> tuple[str, SyncedState]:
    """Build cache-friendly prompt: immutable static header first, volatile deltas at tail."""
    cfg = guardrails or GuardrailConfig()
    same_prev = prev if (prev is not None and prev.conversation_id == conversation_id) else None
    is_deep = (
        same_prev is None
        or same_prev.focus_key != focus_key
        or same_prev.pings_since_sweep >= cfg.light_pings_per_sweep
    )
    prev_sweeps = same_prev.sweeps_since_baseline if same_prev else 0
    is_baseline = same_prev is None or (is_deep and prev_sweeps + 1 >= cfg.sweeps_per_baseline)

    # Immutable static prefix to maximize KV prompt caching.
    prefix_parts = [
        "[Project Autopilot Contract]",
        "Respect task phase (read-only in diagnosis/plan). Verify before claiming completion. Never remove assertions or skip tests.",
    ]
    if new_session:
        prefix_parts.append(NEW_SESSION_BANNER)

    # Volatile tail payload placed after static prefix.
    tail_parts = [f"Mode: {mode} | Sweep: {'deep' if is_deep else 'light'}"]
    tail_parts.append(build_structured_handoff(task, git_summary=git_summary).strip())
    if task.verification_command:
        tail_parts.append(f"Verification command: `{task.verification_command}`")
    delta = lessons_delta(lessons, None if is_baseline else (same_prev.lesson_hashes if same_prev else None))
    if delta:
        tail_parts.append(delta)

    curr_hashes = lesson_hashes(lessons)
    stopped_epoch = (task.stopped_at or task.updated_at).timestamp()
    sweep_tasks = {task.id: stopped_epoch} if is_deep else {**(same_prev.sweep_tasks if same_prev else {}), task.id: stopped_epoch}

    next_state = SyncedState(
        conversation_id=conversation_id,
        at=utc_now(),
        mode=mode,
        focus_key=focus_key,
        lesson_hashes=curr_hashes,
        pings_since_sweep=0 if is_deep else (same_prev.pings_since_sweep + 1 if same_prev else 1),
        sweeps_since_baseline=0 if is_baseline else prev_sweeps + (1 if is_deep else 0),
        sweep_tasks=sweep_tasks,
    )
    return "\n\n".join(prefix_parts + ["\n".join(tail_parts)]), next_state
