"""Pydantic data models and strict invariants for Project Autopilot."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

TaskStatus = Literal[
    "pending",
    "running",
    "stopped",
    "proposed_review",
    "completed",
    "paused_by_user",
    "needs_human",
]
TaskPhase = Literal["diagnosis", "plan", "implementation", "verification"]
TaskKind = Literal["feature", "bugfix", "refactor", "chore", "research"]
AutonomyMode = Literal["learning", "auto"]
LessonKind = Literal["general_preference", "project_decision", "temporary_instruction", "exception"]
LessonScope = Literal["general", "project", "task"]
ReviewVerdict = Literal["unblock", "retry", "finished", "needs_human", "skipped"]
ReviewDecision = Literal["approve", "correct", "skip"]

DURABLE_LESSON_KINDS: frozenset[str] = frozenset({"general_preference", "project_decision"})
EPHEMERAL_LESSON_KINDS: frozenset[str] = frozenset({"temporary_instruction", "exception"})
READ_ONLY_PHASES: frozenset[str] = frozenset({"diagnosis", "plan"})


def utc_now() -> datetime:
    """Return timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def ensure_aware(value: datetime | None, field_name: str = "timestamp") -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must include an explicit timezone offset")
    return value.astimezone(timezone.utc)


class ProjectProfile(BaseModel):
    """Profile metadata for a registered workspace."""

    workspace_path: str
    name: str
    tech_stack: list[str] = Field(default_factory=list)
    test_command: str | None = None
    lint_command: str | None = None
    build_command: str | None = None
    mode: AutonomyMode = "learning"
    autonomy_enabled: bool = True
    last_learned_commit: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class TaskRecord(BaseModel):
    """Tracked task inside the workspace DAG."""

    id: str
    workspace_path: str
    title: str
    description: str = ""
    status: TaskStatus = "pending"
    phase: TaskPhase = "implementation"
    kind: TaskKind = "feature"
    priority: int = 100
    pinned: bool = False
    depends_on: list[str] = Field(default_factory=list)
    acceptance_criteria: str = ""
    verification_command: str | None = None
    conversation_id: str | None = None
    parent_conversation_id: str | None = None
    git_branch: str | None = None
    worktree_path: str | None = None
    allocated_port: int | None = None
    last_checkpoint_sha: str | None = None
    stop_reason: str | None = None
    last_error: str | None = None
    retry_count: int = 0
    max_retries: int = 3
    next_retry_at: datetime | None = None
    heartbeat_at: datetime | None = None
    stopped_at: datetime | None = None
    last_user_input_at: datetime | None = None
    active_subagents: int = 0
    handoff_notes: str = ""
    proposed_action: str | None = None
    proposed_verdict: ReviewVerdict | None = None
    last_review_run: int | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class ScopedLesson(BaseModel):
    """Director-style scoped memory separating exact operator words from interpretation."""

    id: str
    created_at: datetime = Field(default_factory=utc_now)
    kind: LessonKind
    scope: LessonScope = "task"
    target: str | None = None
    operator_words: str
    interpretation: str
    reason: str = "Not explicitly stated; recorded by agent."
    applies_when: str
    ends_when: str | None = None
    expires_at: datetime | None = None
    disabled: bool = False
    auto_discovered: bool = False
    ended_at: datetime | None = None
    ended_evidence: str | None = None
    source_run: int | None = None
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    hit_count: int = Field(default=0, ge=0)

    @field_validator("operator_words", "interpretation", "applies_when")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("field must not be empty")
        return stripped

    @field_validator("created_at", "expires_at", "ended_at")
    @classmethod
    def _tz_aware(cls, v: datetime | None) -> datetime | None:
        return ensure_aware(v, "datetime field")

    @model_validator(mode="after")
    def _check_scope_and_lifetime(self) -> "ScopedLesson":
        if self.scope in ("project", "task") and not (self.target and self.target.strip()):
            raise ValueError(f"scope={self.scope!r} requires a non-empty target")
        if self.kind == "project_decision" and self.scope != "project":
            raise ValueError("project_decision lessons must use scope='project'")
        if self.kind == "temporary_instruction" and not (self.ends_when or self.expires_at):
            raise ValueError("temporary_instruction requires ends_when or expires_at")
        return self

    @property
    def is_durable(self) -> bool:
        return self.kind in DURABLE_LESSON_KINDS

    def is_active(self, now: datetime | None = None) -> bool:
        ref = ensure_aware(now or utc_now(), "now")
        assert ref is not None
        if self.disabled or self.ended_at is not None:
            return False
        if self.expires_at is not None and self.expires_at <= ref:
            return False
        return True


class PriorityConfig(BaseModel):
    """Deterministic selection weights (task weight overrides project weight)."""

    projects: dict[str, float] = Field(default_factory=dict)
    threads: dict[str, float] = Field(default_factory=dict)
    extra: Literal["forbid"] | None = None

    model_config = {"extra": "forbid"}

    @field_validator("projects", "threads")
    @classmethod
    def _positive_finite(cls, mapping: dict[str, float]) -> dict[str, float]:
        for key, weight in mapping.items():
            if not isinstance(weight, (int, float)) or isinstance(weight, bool):
                raise ValueError(f"priority weight for {key!r} must be a number")
            if not math.isfinite(weight) or weight <= 0:
                raise ValueError(f"priority weight for {key!r} must be finite and > 0")
        return {k: float(v) for k, v in mapping.items()}

    def weight_for(self, workspace_path: str, task_id: str) -> tuple[float, Literal["thread", "project", "default"]]:
        if task_id in self.threads:
            return self.threads[task_id], "thread"
        if workspace_path in self.projects:
            return self.projects[workspace_path], "project"
        return 1.0, "default"


class GraduationState(BaseModel):
    """Tracks learning-mode progress toward autonomous operation."""

    reviewed: int = 0
    approved: int = 0
    corrected: int = 0
    skipped: int = 0
    goal: int = 30
    offered_milestones: list[int] = Field(default_factory=list)


class ReviewRun(BaseModel):
    """Append-only audit entry stored in state/log.jsonl."""

    run: int
    event: Literal["review", "override", "outcome", "confirm", "lesson_end"]
    ts: datetime = Field(default_factory=utc_now)
    workspace_path: str | None = None
    task_id: str | None = None
    verdict: ReviewVerdict | None = None
    decision: ReviewDecision | None = None
    proposed_action: str | None = None
    reason: str = ""
    operator_words: str | None = None
    delivery_status: str | None = None
    confirmed_resumed: bool | None = None
    lesson_id: str | None = None
    evidence: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class FileClaim(BaseModel):
    """Exclusive file ownership entry for parallel agents/worktrees."""

    workspace_path: str
    file_path: str
    owner_id: str
    task_id: str | None = None
    claimed_at: datetime = Field(default_factory=utc_now)
    expires_at: datetime | None = None


class TraceEvent(BaseModel):
    """Structured observability span event."""

    ts: datetime = Field(default_factory=utc_now)
    workspace_path: str
    task_id: str | None = None
    conversation_id: str | None = None
    event_type: str
    tool_name: str | None = None
    phase: str | None = None
    duration_ms: int | None = None
    error: str | None = None
    chars_saved: int = 0
    tokens_saved_est: int = 0
    metadata: dict[str, Any] = Field(default_factory=dict)


class SyncedState(BaseModel):
    """Delta prompt sync snapshot (avoids re-sending unchanged lessons)."""

    conversation_id: str
    at: datetime = Field(default_factory=utc_now)
    mode: AutonomyMode = "learning"
    focus_key: str = ""
    lesson_hashes: dict[str, str] = Field(default_factory=dict)
    pings_since_sweep: int = 0
    sweeps_since_baseline: int = 0
    sweep_tasks: dict[str, float] = Field(default_factory=dict)


class DiffStats(BaseModel):
    """Git diff summary used by Blast-Radius and Silent Failure guards."""

    files_changed: list[str] = Field(default_factory=list)
    insertions: int = 0
    deletions: int = 0
    raw_diff: str = ""

    @property
    def total_lines(self) -> int:
        return self.insertions + self.deletions


class RunDispatchResult(BaseModel):
    """Result returned by a TaskRunner adapter."""

    ok: bool
    runner: str
    action: str
    conversation_id: str | None = None
    message: str = ""
    command: list[str] = Field(default_factory=list)
    error: str | None = None
