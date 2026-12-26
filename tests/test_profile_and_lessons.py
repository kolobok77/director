"""Tests for Director-style operator profile, dual JSONL journals, expiry, end-lesson, and FTS5 search."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from project_autopilot.models import ScopedLesson


def test_template_copy_does_not_overwrite(autopilot_env) -> None:
    cfg, store, _ = autopilot_env
    created = store.ensure_starter_profile()
    assert set(created) == {"what.md", "how.md", "limits.md", "qa.md"}
    what_path = cfg.profile_dir / "what.md"
    what_path.write_text("# Custom Operator Rules\n", encoding="utf-8")
    created_again = store.ensure_starter_profile()
    assert created_again == []
    assert what_path.read_text(encoding="utf-8") == "# Custom Operator Rules\n"


def test_dual_journals_verbatim_separation_and_lifecycle(autopilot_env) -> None:
    cfg, store, db = autopilot_env
    now = datetime.now(timezone.utc)

    durable = ScopedLesson(
        id="1.1",
        kind="project_decision",
        scope="project",
        target="/tmp/demo-proj",
        operator_words="Always run mypy on auth/ before committing.",
        interpretation="Run mypy type checks when modifying auth/.",
        applies_when="Editing auth/ modules in demo-proj.",
    )
    temp = ScopedLesson(
        id="1.2",
        kind="temporary_instruction",
        scope="task",
        target="task-abc",
        operator_words="Hold task-abc while I test Redis failover.",
        interpretation="Do not resume task-abc until operator releases hold.",
        applies_when="Redis failover test is still running.",
        expires_at=now + timedelta(hours=2),
    )
    expired = ScopedLesson(
        id="1.3",
        kind="temporary_instruction",
        scope="task",
        target="task-old",
        operator_words="Skip until yesterday.",
        interpretation="Already expired hold.",
        applies_when="Temporary freeze.",
        expires_at=now - timedelta(minutes=10),
    )

    store.record_lesson(durable)
    store.record_lesson(temp)
    store.record_lesson(expired)
    for l in (durable, temp, expired):
        db.index_lesson(l)

    # Durable goes to profile/lessons.jsonl; temporary goes to state/lessons.jsonl.
    assert "1.1" in store.durable_lessons_path.read_text(encoding="utf-8")
    assert "1.2" not in store.durable_lessons_path.read_text(encoding="utf-8")
    assert "1.2" in store.ephemeral_lessons_path.read_text(encoding="utf-8")

    # FTS5 safely handles punctuation like "auth/".
    hits = db.search_lessons("mypy auth/foo.py:12", workspace_path="/tmp/demo-proj", active_only=True, now=now)
    assert [h.id for h in hits] == ["1.1"]

    # Expired lesson excluded from active list.
    active_ids = {l.id for l in store.load_lessons(active_only=True, now=now)}
    assert active_ids == {"1.1", "1.2"}

    # Toggle disables without deleting.
    toggled = store.toggle_lesson("1.1", disabled=True)
    db.index_lesson(toggled)
    assert "1.1" not in {l.id for l in store.load_lessons(active_only=True, now=now)}
    re_enabled = store.toggle_lesson("1.1", disabled=False)
    db.index_lesson(re_enabled)
    assert "1.1" in {l.id for l in store.load_lessons(active_only=True, now=now)}

    # End lesson preserves original verbatim words and appends evidence.
    ended = store.end_lesson("1.2", evidence="Operator confirmed Redis test completed.")
    db.index_lesson(ended)
    assert ended.ended_evidence == "Operator confirmed Redis test completed."
    assert "1.2" not in {l.id for l in store.load_lessons(active_only=True, now=now)}
    assert "Always run mypy on auth/" in (cfg.profile_dir / "qa.md").read_text(encoding="utf-8")


def test_lesson_validation_rules() -> None:
    with pytest.raises(ValueError):
        ScopedLesson(
            id="bad-1",
            kind="temporary_instruction",
            scope="task",
            target="t1",
            operator_words="wait",
            interpretation="wait",
            applies_when="now",
        )
    with pytest.raises(ValueError):
        ScopedLesson(
            id="bad-2",
            kind="project_decision",
            scope="general",
            operator_words="rule",
            interpretation="rule",
            applies_when="always",
        )
    with pytest.raises(ValueError):
        ScopedLesson(
            id="bad-3",
            kind="exception",
            scope="task",
            target="t1",
            operator_words="once",
            interpretation="once",
            applies_when="now",
            expires_at=datetime(2026, 12, 26, 12, 0),  # naive datetime rejected
        )
