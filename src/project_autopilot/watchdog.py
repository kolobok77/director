"""Zero-Token Watchdog with Director learning->auto graduation and Pre-Delivery Recheck."""

from __future__ import annotations

import hashlib
import time
import uuid
from datetime import datetime, timedelta
from typing import Any

from .config import AutopilotConfig
from .db import AutopilotDB
from .focus import merge_seen, select_focus_tasks
from .git_worktree import GitWorktreeManager
from .learning import sync_learned_rules
from .models import (
    ReviewDecision,
    ReviewRun,
    ReviewVerdict,
    ScopedLesson,
    TaskRecord,
    TraceEvent,
    utc_now,
)
from .profile_store import ProfileStore
from .prompt_sync import build_cache_friendly_ping
from .runner import TaskRunner, resolve_runner


def compute_backoff_seconds(retry_count: int, base: int = 60, cap: int = 3600) -> int:
    return min(cap, base * (2 ** max(0, retry_count)))


class WatchdogEngine:
    """Monitors stale/stopped tasks and coordinates safe recovery across learning and auto modes."""

    def __init__(
        self,
        config: AutopilotConfig,
        db: AutopilotDB,
        profile_store: ProfileStore,
        runner: TaskRunner | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.profile_store = profile_store
        self.runner = runner or resolve_runner(config)

    def detect_stale_tasks(self, workspace_path: str | None = None, now: datetime | None = None) -> list[TaskRecord]:
        """Mark running tasks whose heartbeat exceeded stale_heartbeat_seconds as stopped."""
        ref = now or utc_now()
        timeout_sec = self.config.guardrails.stale_heartbeat_seconds
        recovered: list[TaskRecord] = []
        for task in self.db.list_tasks(workspace_path=workspace_path, status="running"):
            beat = task.heartbeat_at or task.updated_at
            if (ref - beat).total_seconds() > timeout_sec:
                updated = self.db.update_task(
                    task.id,
                    status="stopped",
                    stop_reason="HEARTBEAT_TIMEOUT",
                    stopped_at=ref,
                    next_retry_at=ref,
                    last_error=f"No heartbeat for >{timeout_sec}s",
                )
                self.profile_store.record_trace(
                    TraceEvent(
                        workspace_path=task.workspace_path,
                        task_id=task.id,
                        conversation_id=task.conversation_id,
                        event_type="stale_heartbeat_detected",
                        phase=task.phase,
                    )
                )
                recovered.append(updated)
        return recovered

    def _pre_delivery_recheck(self, task_id: str, now: datetime, interval_minutes: int) -> tuple[bool, str]:
        """Race-free check immediately before dispatching a message/resume."""
        latest = self.db.get_task(task_id)
        if latest is None:
            return False, "task_deleted"
        if latest.status == "paused_by_user":
            return False, "paused_by_user"
        if latest.status == "running":
            return False, "already_running"
        if latest.status not in ("stopped", "pending", "proposed_review"):
            return False, f"unexpected_status:{latest.status}"
        if latest.active_subagents > 0:
            return False, "busy_subagents"
        quiet = (
            self.config.guardrails.fast_quiet_seconds
            if interval_minutes <= self.config.guardrails.fast_interval_minutes
            else self.config.guardrails.quiet_seconds
        )
        if latest.last_user_input_at and (now - latest.last_user_input_at).total_seconds() < quiet:
            return False, "recent_user_input"
        return True, "ok"

    def _escalate_max_retries(self, task: TaskRecord, now: datetime) -> TaskRecord:
        updated = self.db.update_task(
            task.id,
            status="needs_human",
            stop_reason=task.stop_reason or "MAX_RETRIES_EXCEEDED",
            handoff_notes=(
                f"{task.handoff_notes}\nEscalated after {task.retry_count}/{task.max_retries} retries. "
                f"Last error: {task.last_error or 'unknown'}"
            ).strip(),
        )
        run_no = self.profile_store.next_run_number()
        self.profile_store.append_review_event(
            ReviewRun(
                run=run_no,
                event="review",
                ts=now,
                workspace_path=task.workspace_path,
                task_id=task.id,
                verdict="needs_human",
                reason=f"Exhausted retry limit ({task.retry_count}/{task.max_retries}).",
            )
        )
        return updated

    def _build_dispatch_prompt(self, task: TaskRecord, mode: str, lessons: list[ScopedLesson]) -> str:
        git = GitWorktreeManager(task.workspace_path)
        git_summary = git.status_short(cwd=task.worktree_path and __import__("pathlib").Path(task.worktree_path))
        conv_id = task.conversation_id or f"new-{task.id}"
        prev = self.db.load_synced_state(conv_id)
        focus_key = hashlib.sha256(f"{task.workspace_path}:{task.id}:{task.phase}".encode()).hexdigest()[:12]
        prompt, next_state = build_cache_friendly_ping(
            conversation_id=conv_id,
            mode="auto" if mode == "auto" else "learning",
            focus_key=focus_key,
            task=task,
            lessons=lessons,
            prev=prev,
            guardrails=self.config.guardrails,
            new_session=task.conversation_id is None,
            git_summary=git_summary,
        )
        self.db.save_synced_state(next_state)
        return prompt

    def _dispatch_task(
        self,
        task: TaskRecord,
        *,
        mode: str,
        now: datetime,
        interval_minutes: int,
        force: bool = False,
        expected_statuses: tuple[str, ...] = ("stopped", "pending", "proposed_review"),
    ) -> dict[str, Any]:
        if not force:
            ok, reason = self._pre_delivery_recheck(task.id, now, interval_minutes)
            if not ok:
                return {"task_id": task.id, "action": "skipped", "reason": reason}

        if not self.db.claim_task_for_run(task.id, expected_statuses):
            return {"task_id": task.id, "action": "skipped", "reason": "claim_race"}

        lessons = self.db.search_lessons(
            query=f"{task.title} {task.last_error or ''}",
            workspace_path=task.workspace_path,
            active_only=True,
            limit=8,
            now=now,
        )
        prompt = self._build_dispatch_prompt(task, mode, lessons)
        result = self.runner.dispatch(task, prompt, new_conversation=task.conversation_id is None)
        self.db.record_task_run(
            task_id=task.id,
            workspace_path=task.workspace_path,
            runner=result.runner,
            status="delivered" if result.ok else "failed",
            message=result.message,
            error=result.error,
        )

        run_no = self.profile_store.next_run_number()
        if result.ok:
            updates: dict[str, Any] = {
                "retry_count": task.retry_count + (1 if task.status in ("stopped", "proposed_review") else 0),
                "heartbeat_at": now,
                "next_retry_at": None,
            }
            if result.conversation_id:
                updates["conversation_id"] = result.conversation_id
            self.db.update_task(task.id, **updates)
            self.profile_store.append_review_event(
                ReviewRun(
                    run=run_no,
                    event="outcome",
                    ts=now,
                    workspace_path=task.workspace_path,
                    task_id=task.id,
                    verdict="retry" if task.status in ("stopped", "proposed_review") else "unblock",
                    delivery_status="delivered",
                    confirmed_resumed=True,
                    reason=f"Dispatched via {result.runner} ({result.action})",
                )
            )
            return {
                "task_id": task.id,
                "action": "dispatched",
                "runner": result.runner,
                "dispatch_action": result.action,
                "run": run_no,
            }

        backoff = compute_backoff_seconds(
            task.retry_count + 1,
            self.config.guardrails.base_backoff_seconds,
            self.config.guardrails.max_backoff_seconds,
        )
        next_retry = now + timedelta(seconds=backoff)
        self.db.update_task(
            task.id,
            status="stopped",
            retry_count=task.retry_count + 1,
            stopped_at=now,
            next_retry_at=next_retry,
            last_error=result.error or "dispatch_failed",
        )
        self.profile_store.append_review_event(
            ReviewRun(
                run=run_no,
                event="outcome",
                ts=now,
                workspace_path=task.workspace_path,
                task_id=task.id,
                delivery_status="failed",
                confirmed_resumed=False,
                reason=result.error or "dispatch_failed",
            )
        )
        return {"task_id": task.id, "action": "dispatch_failed", "error": result.error}

    def tick(
        self,
        *,
        workspace_path: str | None = None,
        interval_minutes: int = 5,
        max_tasks: int = 1,
        now: datetime | None = None,
        pinned_only: bool = False,
        director_conversation_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute one Zero-Token Focus Gate watchdog sweep."""
        ref = now or utc_now()
        stale = self.detect_stale_tasks(workspace_path=workspace_path, now=ref)

        project = self.db.get_project(workspace_path) if workspace_path else None
        mode = project.mode if project else self.config.default_mode
        autonomy_enabled = project.autonomy_enabled if project else True

        tasks = self.db.list_tasks(workspace_path=workspace_path)
        priorities = self.profile_store.read_priorities()
        seen = self.db.load_seen_map()
        deprio_raw = self.db.get_kv("last_deprioritize_ids", [])
        deprio = set(deprio_raw) if isinstance(deprio_raw, list) else set()

        focus = select_focus_tasks(
            tasks,
            now=ref,
            interval_minutes=interval_minutes,
            seen=seen,
            priorities=priorities,
            guardrails=self.config.guardrails,
            pinned_only=pinned_only,
            workspace_filter=workspace_path,
            director_conversation_id=director_conversation_id,
            deprioritize_ids=deprio,
        )

        actions: list[dict[str, Any]] = []
        checked_seen: dict[str, float] = {}
        handled = 0

        for candidate in focus.unseen_candidates:
            if handled >= max_tasks:
                break
            stopped_epoch = (candidate.stopped_at or candidate.updated_at).timestamp()
            checked_seen[candidate.id] = stopped_epoch

            if candidate.retry_count >= candidate.max_retries:
                self._escalate_max_retries(candidate, ref)
                actions.append({"task_id": candidate.id, "action": "escalated_needs_human"})
                handled += 1
                continue

            if mode == "learning":
                verdict: ReviewVerdict = "retry" if (candidate.stop_reason or "").upper() != "NO_TOOL_CALL" else "unblock"
                proposal = (
                    f"Resume task {candidate.id} ({candidate.title}) in phase '{candidate.phase}' "
                    f"after '{candidate.stop_reason or 'stopped'}'."
                )
                run_no = self.profile_store.next_run_number()
                self.db.update_task(
                    candidate.id,
                    status="proposed_review",
                    proposed_action=proposal,
                    proposed_verdict=verdict,
                    last_review_run=run_no,
                )
                self.profile_store.append_review_event(
                    ReviewRun(
                        run=run_no,
                        event="review",
                        ts=ref,
                        workspace_path=candidate.workspace_path,
                        task_id=candidate.id,
                        verdict=verdict,
                        proposed_action=proposal,
                        reason=f"Proposed in learning mode ({candidate.stop_reason or 'stopped'})",
                    )
                )
                actions.append({"task_id": candidate.id, "action": "proposed_review", "run": run_no, "proposal": proposal})
                handled += 1
            elif autonomy_enabled:
                outcome = self._dispatch_task(
                    candidate,
                    mode="auto",
                    now=ref,
                    interval_minutes=interval_minutes,
                    expected_statuses=("stopped",),
                )
                actions.append(outcome)
                handled += 1

        # Pick ready pending tasks when autonomous mode is enabled and slots remain.
        if mode == "auto" and autonomy_enabled and handled < max_tasks:
            for ready_task in self.db.get_ready_pending_tasks(workspace_path=workspace_path):
                if handled >= max_tasks:
                    break
                outcome = self._dispatch_task(
                    ready_task,
                    mode="auto",
                    now=ref,
                    interval_minutes=interval_minutes,
                    force=True,
                    expected_statuses=("pending",),
                )
                actions.append(outcome)
                handled += 1

        if checked_seen:
            new_seen = merge_seen(seen, checked_seen, ref.timestamp(), self.config.guardrails.seen_ttl_days)
            self.db.save_seen_map(new_seen)
            self.db.set_kv("last_deprioritize_ids", list(checked_seen.keys()))

        return {
            "zero_token_idle": len(actions) == 0 and len(stale) == 0,
            "mode": mode,
            "stale_recovered": [t.id for t in stale],
            "eligible_stopped": len(focus.all_candidates),
            "unseen_stopped": len(focus.unseen_candidates),
            "actions": actions,
        }

    def delegate_task(self, task_id: str, now: datetime | None = None) -> dict[str, Any]:
        """Immediately execute/resume a task even when the project is in learning mode."""
        ref = now or utc_now()
        task = self.db.get_task(task_id)
        if task is None:
            raise KeyError(f"Task {task_id!r} not found")
        if task.status == "paused_by_user":
            task = self.db.update_task(task.id, status="pending", stop_reason=None)
        if task.status not in ("stopped", "pending", "proposed_review"):
            return {"task_id": task.id, "action": "skipped", "reason": f"status:{task.status}"}
        return self._dispatch_task(
            task,
            mode="auto",
            now=ref,
            interval_minutes=1,
            force=True,
            expected_statuses=(task.status,),
        )

    def handle_review_decision(
        self,
        *,
        run_number: int,
        decision: ReviewDecision,
        operator_words: str = "",
        interpretation: str = "",
        lesson_kind: str | None = None,
        lesson_scope: str | None = None,
        applies_when: str = "",
        ends_when: str | None = None,
        expires_at: datetime | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Process approve / correct / skip on a learning-mode proposal and track 10/20/30 milestones."""
        ref = now or utc_now()
        events = self.profile_store.load_review_events()
        target_review = next((e for e in events if e.run == run_number and e.event == "review"), None)
        if target_review is None or not target_review.task_id:
            raise KeyError(f"Review run #{run_number} not found")
        task = self.db.get_task(target_review.task_id)
        if task is None:
            raise KeyError(f"Task {target_review.task_id!r} not found")

        grad = self.profile_store.load_graduation()
        grad.reviewed += 1
        recorded_lesson: ScopedLesson | None = None

        if decision == "approve":
            grad.approved += 1
            dispatch = self._dispatch_task(
                task,
                mode="auto",
                now=ref,
                interval_minutes=1,
                force=True,
                expected_statuses=("proposed_review", "stopped", "pending"),
            )
            outcome: dict[str, Any] = {"decision": "approve", "dispatch": dispatch}
        elif decision == "skip":
            grad.skipped += 1
            self.db.update_task(task.id, status="needs_human", proposed_action=None)
            outcome = {"decision": "skip", "task_id": task.id}
        else:
            grad.corrected += 1
            self.db.update_task(task.id, status="needs_human", proposed_action=None)
            if operator_words.strip():
                kind = lesson_kind or "project_decision"
                scope = lesson_scope or ("project" if kind == "project_decision" else "task")
                target = task.workspace_path if scope == "project" else (task.id if scope == "task" else None)
                lid = f"{run_number}.{uuid.uuid4().hex[:4]}"
                recorded_lesson = ScopedLesson(
                    id=lid,
                    created_at=ref,
                    kind=kind,  # type: ignore[arg-type]
                    scope=scope,  # type: ignore[arg-type]
                    target=target,
                    operator_words=operator_words.strip(),
                    interpretation=(interpretation or operator_words).strip(),
                    reason="Recorded from operator correction during learning mode.",
                    applies_when=(applies_when or f"Working on similar tasks in {task.workspace_path}").strip(),
                    ends_when=ends_when,
                    expires_at=expires_at,
                    source_run=run_number,
                    confidence=0.95,
                )
                self.profile_store.record_lesson(recorded_lesson)
                self.db.index_lesson(recorded_lesson)
                sync_learned_rules(task.workspace_path, self.profile_store, self.db, max_bytes=self.config.guardrails.max_rules_bytes)
            outcome = {"decision": "correct", "task_id": task.id, "lesson_id": recorded_lesson.id if recorded_lesson else None}

        self.profile_store.append_review_event(
            ReviewRun(
                run=run_number,
                event="override" if decision == "correct" else "outcome",
                ts=ref,
                workspace_path=task.workspace_path,
                task_id=task.id,
                decision=decision,
                operator_words=operator_words.strip() or None,
                lesson_id=recorded_lesson.id if recorded_lesson else None,
            )
        )

        milestone_reached: int | None = None
        for m in self.config.guardrails.graduation_milestones:
            if grad.reviewed >= m and m not in grad.offered_milestones:
                milestone_reached = m
                grad.offered_milestones.append(m)
        goal_reached = grad.reviewed >= grad.goal
        self.profile_store.save_graduation(grad)

        return {
            **outcome,
            "graduation": grad.model_dump(mode="json"),
            "milestone_reached": milestone_reached,
            "goal_reached": goal_reached,
        }

    def run_forever(self, workspace_path: str | None = None, interval_seconds: int = 60, max_ticks: int | None = None) -> None:
        ticks = 0
        while max_ticks is None or ticks < max_ticks:
            self.tick(workspace_path=workspace_path, interval_minutes=max(1, interval_seconds // 60))
            ticks += 1
            if max_ticks is not None and ticks >= max_ticks:
                break
            time.sleep(max(1, interval_seconds))
