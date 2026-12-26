"""Zero-Token Pre-Flight Focus Gate adapted from David Ondrej's Director (pick.ts & priorities.md)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone

from .config import GuardrailConfig
from .models import PriorityConfig, TaskRecord

MAX_SEEN_ENTRIES = 500


@dataclass(frozen=True)
class FocusSelection:
    all_candidates: list[TaskRecord]
    unseen_candidates: list[TaskRecord]
    skipped_reasons: dict[str, str]
    priority_sources: dict[str, tuple[float, str]]


def quiet_seconds_for_interval(interval_minutes: int, guardrails: GuardrailConfig) -> int:
    """Fast polling intervals (<=2 min) shorten the quiet window to 60s; default is 180s."""
    return guardrails.fast_quiet_seconds if interval_minutes <= guardrails.fast_interval_minutes else guardrails.quiet_seconds


def prune_seen(seen: dict[str, float], now_ts: float, ttl_days: int = 30) -> dict[str, float]:
    cutoff = now_ts - ttl_days * 86_400
    filtered = [
        (tid, ts)
        for tid, ts in seen.items()
        if isinstance(ts, (int, float)) and math.isfinite(ts) and ts >= cutoff
    ]
    filtered.sort(key=lambda item: item[1], reverse=True)
    return dict(filtered[:MAX_SEEN_ENTRIES])


def merge_seen(
    seen: dict[str, float],
    checked: dict[str, float],
    now_ts: float,
    ttl_days: int = 30,
) -> dict[str, float]:
    merged = dict(seen)
    changed = False
    for tid, at_ts in checked.items():
        if at_ts > merged.get(tid, 0.0):
            merged[tid] = at_ts
            changed = True
    return prune_seen(merged, now_ts, ttl_days) if changed else seen


def _stopped_epoch(task: TaskRecord) -> float:
    ts = task.stopped_at or task.updated_at
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.timestamp()


def _urgency_rank(task: TaskRecord) -> int:
    """Higher value = more urgent: errors & heartbeat timeouts outrank plain stops."""
    if task.status == "stopped":
        reason = (task.stop_reason or "").upper()
        if "HEARTBEAT" in reason or "ERROR" in reason or "DOOM" in reason:
            return 3
        return 2
    return 1


def select_focus_tasks(
    tasks: list[TaskRecord],
    *,
    now: datetime,
    interval_minutes: int,
    seen: dict[str, float],
    priorities: PriorityConfig | None = None,
    guardrails: GuardrailConfig | None = None,
    pinned_only: bool = False,
    workspace_filter: str | None = None,
    director_conversation_id: str | None = None,
    deprioritize_ids: set[str] | None = None,
    busy_parent_ids: set[str] | None = None,
) -> FocusSelection:
    """Pure deterministic Zero-Token Focus Gate.

    Filters ineligible tasks before any LLM/agent invocation:
    - excludes running, completed, paused_by_user, proposed_review, needs_human
    - excludes director's own conversation and parents with live subagents
    - enforces quiet_seconds since stopped_at and last_user_input_at
    - drops unpinned tasks older than max_unpinned_age_days (pinned tasks remain exempt)
    - ranks deterministically: urgency -> priority weight -> Tier 1 (<=48h) before Tier 2 (<=7d/pinned)
      -> deprioritize_ids rotation -> explicit task priority -> oldest idle first -> task ID
    """
    cfg = guardrails or GuardrailConfig()
    prio = priorities or PriorityConfig()
    now_ts = now.astimezone(timezone.utc).timestamp() if now.tzinfo else now.replace(tzinfo=timezone.utc).timestamp()
    quiet_sec = quiet_seconds_for_interval(interval_minutes, cfg)
    recent_cutoff_sec = cfg.recent_tier_hours * 3600
    max_unpinned_sec = cfg.max_unpinned_age_days * 86_400
    deprio = deprioritize_ids or set()
    busy_parents = busy_parent_ids or set()

    eligible: list[TaskRecord] = []
    skipped: dict[str, str] = {}
    prio_info: dict[str, tuple[float, str]] = {}

    for task in tasks:
        if workspace_filter and task.workspace_path != workspace_filter:
            continue
        if director_conversation_id and task.conversation_id == director_conversation_id:
            skipped[task.id] = "director_self"
            continue
        if task.status == "paused_by_user":
            skipped[task.id] = "paused_by_user"
            continue
        if task.status != "stopped":
            skipped[task.id] = f"status:{task.status}"
            continue
        if task.active_subagents > 0 or task.id in busy_parents:
            skipped[task.id] = "busy_subagents"
            continue
        if pinned_only and not task.pinned:
            skipped[task.id] = "not_pinned"
            continue

        stopped_ts = _stopped_epoch(task)
        if now_ts - stopped_ts < quiet_sec:
            skipped[task.id] = "quiet_window"
            continue
        if task.last_user_input_at is not None:
            user_ts = task.last_user_input_at.astimezone(timezone.utc).timestamp()
            if now_ts - user_ts < quiet_sec:
                skipped[task.id] = "recent_user_input"
                continue
        if not task.pinned and (now_ts - stopped_ts > max_unpinned_sec):
            skipped[task.id] = "unpinned_too_old"
            continue
        if task.next_retry_at is not None:
            retry_ts = task.next_retry_at.astimezone(timezone.utc).timestamp()
            if retry_ts > now_ts:
                skipped[task.id] = "backoff_active"
                continue

        prio_info[task.id] = prio.weight_for(task.workspace_path, task.id)
        eligible.append(task)

    def sort_key(task: TaskRecord) -> tuple:
        stopped_ts = _stopped_epoch(task)
        is_recent_tier = 1 if (now_ts - stopped_ts <= recent_cutoff_sec) else 0
        weight, _ = prio_info[task.id]
        is_fresh_rotation = 0 if task.id in deprio else 1
        return (
            -_urgency_rank(task),
            -weight,
            -is_recent_tier,
            -is_fresh_rotation,
            -int(task.pinned),
            -task.priority,
            stopped_ts,
            task.id,
        )

    ordered = sorted(eligible, key=sort_key)[: cfg.max_focus_tasks]
    unseen = [t for t in ordered if _stopped_epoch(t) > seen.get(t.id, 0.0)]

    return FocusSelection(
        all_candidates=ordered,
        unseen_candidates=unseen,
        skipped_reasons=skipped,
        priority_sources=prio_info,
    )
