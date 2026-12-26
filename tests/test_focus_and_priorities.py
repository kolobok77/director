"""Tests for Zero-Token Focus Gate, quiet windows, 48h/7d tiers, pinned exemption, and priorities."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from project_autopilot.config import GuardrailConfig
from project_autopilot.focus import merge_seen, prune_seen, select_focus_tasks
from project_autopilot.models import PriorityConfig, TaskRecord


def _now() -> datetime:
    return datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


def test_quiet_window_and_fast_interval() -> None:
    now = _now()
    t = TaskRecord(
        id="t1",
        workspace_path="/w",
        title="Stopped recently",
        status="stopped",
        stopped_at=now - timedelta(seconds=90),
    )
    # Normal interval (5m) uses 180s quiet window -> excluded.
    res_normal = select_focus_tasks([t], now=now, interval_minutes=5, seen={})
    assert res_normal.all_candidates == []
    assert res_normal.skipped_reasons["t1"] == "quiet_window"

    # Fast interval (<=2m) uses 60s quiet window -> included.
    res_fast = select_focus_tasks([t], now=now, interval_minutes=2, seen={})
    assert [x.id for x in res_fast.all_candidates] == ["t1"]


def test_excludes_paused_busy_director_and_old_unpinned() -> None:
    now = _now()
    base = now - timedelta(hours=5)
    tasks = [
        TaskRecord(id="paused", workspace_path="/w", title="Paused", status="paused_by_user", stopped_at=base),
        TaskRecord(id="busy", workspace_path="/w", title="Busy", status="stopped", active_subagents=2, stopped_at=base),
        TaskRecord(id="self", workspace_path="/w", title="Self", status="stopped", conversation_id="dir-1", stopped_at=base),
        TaskRecord(id="old_unpinned", workspace_path="/w", title="Old", status="stopped", pinned=False, stopped_at=now - timedelta(days=10)),
        TaskRecord(id="old_pinned", workspace_path="/w", title="OldPin", status="stopped", pinned=True, stopped_at=now - timedelta(days=10)),
        TaskRecord(id="recent", workspace_path="/w", title="Recent", status="stopped", stopped_at=base),
    ]
    res = select_focus_tasks(
        tasks,
        now=now,
        interval_minutes=5,
        seen={},
        director_conversation_id="dir-1",
    )
    ids = [t.id for t in res.all_candidates]
    assert ids == ["recent", "old_pinned"]
    assert res.skipped_reasons["paused"] == "paused_by_user"
    assert res.skipped_reasons["busy"] == "busy_subagents"
    assert res.skipped_reasons["self"] == "director_self"
    assert res.skipped_reasons["old_unpinned"] == "unpinned_too_old"


def test_priority_weights_thread_overrides_project_and_zero_token_seen() -> None:
    now = _now()
    stopped = now - timedelta(hours=4)
    t_proj = TaskRecord(id="t_proj", workspace_path="/p1", title="Proj task", status="stopped", stopped_at=stopped)
    t_override = TaskRecord(id="t_over", workspace_path="/p1", title="Override", status="stopped", stopped_at=stopped)
    t_other = TaskRecord(id="t_other", workspace_path="/p2", title="Other", status="stopped", stopped_at=stopped)

    prio = PriorityConfig(projects={"/p1": 0.5, "/p2": 1.0}, threads={"t_over": 3.0})
    res = select_focus_tasks([t_proj, t_override, t_other], now=now, interval_minutes=5, seen={}, priorities=prio)
    assert [t.id for t in res.all_candidates] == ["t_over", "t_other", "t_proj"]
    assert res.priority_sources["t_over"] == (3.0, "thread")
    assert res.priority_sources["t_proj"] == (0.5, "project")

    # Once seen at same stopped timestamp, unseen is empty -> zero-token idle.
    seen = merge_seen({}, {t.id: stopped.timestamp() for t in res.all_candidates}, now.timestamp())
    res2 = select_focus_tasks([t_proj, t_override, t_other], now=now, interval_minutes=5, seen=seen, priorities=prio)
    assert res2.unseen_candidates == []

    # Expired seen entries are pruned cleanly.
    old_seen = prune_seen({"stale": (now - timedelta(days=45)).timestamp(), "keep": now.timestamp()}, now.timestamp(), ttl_days=30)
    assert "stale" not in old_seen and "keep" in old_seen


def test_invalid_priorities_rejected(autopilot_env) -> None:
    cfg, store, _ = autopilot_env
    store.priorities_path.write_text(json.dumps({"projects": {"/p": 0}}), encoding="utf-8")
    with pytest.raises(ValueError):
        store.read_priorities()
    store.priorities_path.write_text(json.dumps({"unknown_key": {}}), encoding="utf-8")
    with pytest.raises(ValueError):
        store.read_priorities()
    assert cfg.profile_dir.exists()
