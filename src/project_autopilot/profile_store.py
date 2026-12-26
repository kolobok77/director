"""Director-style operator profile and flock-protected dual JSONL journals."""

from __future__ import annotations

import fcntl
import json
import shutil
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from .config import AutopilotConfig
from .models import (
    DURABLE_LESSON_KINDS,
    GraduationState,
    PriorityConfig,
    ReviewRun,
    ScopedLesson,
    TraceEvent,
    utc_now,
)

PROFILE_FILES = ("what.md", "how.md", "limits.md", "qa.md")


class ProfileStore:
    """Manages portable profile/ files and state/ append-only journals."""

    def __init__(self, config: AutopilotConfig) -> None:
        self.config = config
        self.config.ensure_dirs()
        self.lock_path = config.state_dir / ".memory.lock"
        self.durable_lessons_path = config.profile_dir / "lessons.jsonl"
        self.ephemeral_lessons_path = config.state_dir / "lessons.jsonl"
        self.priorities_path = config.profile_dir / "priorities.json"
        self.audit_log_path = config.state_dir / "log.jsonl"
        self.traces_path = config.state_dir / "traces.jsonl"
        self.graduation_path = config.state_dir / "graduation.json"

    @contextmanager
    def locked(self) -> Iterator[None]:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def ensure_starter_profile(self) -> list[str]:
        """Copy missing starter profile Markdown files without overwriting operator edits."""
        created: list[str] = []
        templates_dir = self.config.templates_profile_dir
        for name in PROFILE_FILES:
            dest = self.config.profile_dir / name
            if dest.exists():
                continue
            src = templates_dir / name
            if src.exists():
                shutil.copyfile(src, dest)
            else:
                dest.write_text(f"# {name}\n", encoding="utf-8")
            created.append(name)
        return created

    def read_profile_docs(self) -> dict[str, str]:
        """Read what.md, how.md, limits.md, and qa.md contents."""
        self.ensure_starter_profile()
        return {
            name: (self.config.profile_dir / name).read_text(encoding="utf-8")
            for name in PROFILE_FILES
            if (self.config.profile_dir / name).exists()
        }

    def read_priorities(self) -> PriorityConfig:
        """Load profile/priorities.json, failing strictly on malformed JSON or invalid weights."""
        if not self.priorities_path.exists():
            return PriorityConfig()
        raw = json.loads(self.priorities_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("priorities.json must contain a JSON object")
        return PriorityConfig.model_validate(raw)

    def save_priorities(self, priorities: PriorityConfig) -> Path:
        self.priorities_path.write_text(
            json.dumps(priorities.model_dump(mode="json", exclude_none=True), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return self.priorities_path

    def _journal_path(self, durable: bool) -> Path:
        return self.durable_lessons_path if durable else self.ephemeral_lessons_path

    def _append_jsonl(self, path: Path, record: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _read_jsonl(self, path: Path) -> list[dict]:
        if not path.exists():
            return []
        rows: list[dict] = []
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path} line {line_no}: invalid JSON ({exc})") from exc
        return rows

    def record_lesson(self, lesson: ScopedLesson, append_qa: bool = True) -> ScopedLesson:
        """Append a scoped lesson to the durable (profile/) or ephemeral (state/) journal."""
        target_path = self._journal_path(lesson.is_durable)
        with self.locked():
            existing = self._fold_lessons_unlocked()
            if lesson.id in existing:
                raise ValueError(f"Lesson ID {lesson.id!r} already exists; append a new ID instead of overwriting")
            event = {"event": "lesson_add", "ts": utc_now().isoformat(), "lesson": lesson.model_dump(mode="json")}
            self._append_jsonl(target_path, event)
            if append_qa and not lesson.auto_discovered:
                self._append_qa_entry(lesson)
        return lesson

    def end_lesson(self, lesson_id: str, evidence: str, ended_at: datetime | None = None) -> ScopedLesson:
        """Append an ending event with observed evidence without rewriting history."""
        if not evidence.strip():
            raise ValueError("evidence is required to end a lesson")
        with self.locked():
            lessons = self._fold_lessons_unlocked()
            lesson = lessons.get(lesson_id)
            if lesson is None:
                raise KeyError(f"Lesson {lesson_id!r} not found")
            if lesson.ended_at is not None:
                raise ValueError(f"Lesson {lesson_id!r} is already ended")
            ts = ended_at or utc_now()
            event = {
                "event": "lesson_end",
                "ts": ts.isoformat(),
                "lesson_id": lesson_id,
                "evidence": evidence.strip(),
            }
            self._append_jsonl(self._journal_path(lesson.is_durable), event)
            qa_path = self.config.profile_dir / "qa.md"
            if qa_path.exists():
                with qa_path.open("a", encoding="utf-8") as fh:
                    fh.write(
                        f"\n- **[ENDED {lesson_id}]** ({ts.date().isoformat()}): {evidence.strip()}\n"
                    )
            return lesson.model_copy(update={"ended_at": ts, "ended_evidence": evidence.strip()})

    def toggle_lesson(self, lesson_id: str, disabled: bool) -> ScopedLesson:
        """Pause or re-enable a lesson via append-only journal event."""
        with self.locked():
            lessons = self._fold_lessons_unlocked()
            lesson = lessons.get(lesson_id)
            if lesson is None:
                raise KeyError(f"Lesson {lesson_id!r} not found")
            event = {
                "event": "lesson_toggle",
                "ts": utc_now().isoformat(),
                "lesson_id": lesson_id,
                "disabled": bool(disabled),
            }
            self._append_jsonl(self._journal_path(lesson.is_durable), event)
            return lesson.model_copy(update={"disabled": bool(disabled)})

    def _append_qa_entry(self, lesson: ScopedLesson) -> None:
        self.ensure_starter_profile()
        qa_path = self.config.profile_dir / "qa.md"
        scope_label = f"{lesson.scope}:{lesson.target}" if lesson.target else lesson.scope
        lines = [
            "",
            f"## {lesson.id} ({lesson.created_at.date().isoformat()})",
            f"- **Operator words:** {json.dumps(lesson.operator_words, ensure_ascii=False)}",
            f"- **Interpretation:** {lesson.interpretation}",
            f"- **Kind / Scope:** `{lesson.kind}` (`{scope_label}`)",
            f"- **Reason:** {lesson.reason}",
            f"- **Applies when:** {lesson.applies_when}",
        ]
        if lesson.ends_when:
            lines.append(f"- **Ends when:** {lesson.ends_when}")
        if lesson.expires_at:
            lines.append(f"- **Expires at:** `{lesson.expires_at.isoformat()}`")
        with qa_path.open("a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    def _fold_lessons_unlocked(self) -> dict[str, ScopedLesson]:
        records: dict[str, ScopedLesson] = {}
        for durable, path in ((True, self.durable_lessons_path), (False, self.ephemeral_lessons_path)):
            for row in self._read_jsonl(path):
                ev = row.get("event")
                if ev == "lesson_add":
                    lesson = ScopedLesson.model_validate(row["lesson"])
                    if (lesson.kind in DURABLE_LESSON_KINDS) != durable:
                        raise ValueError(f"Lesson {lesson.id!r} stored in wrong journal")
                    records[lesson.id] = lesson
                elif ev == "lesson_end":
                    lid = row["lesson_id"]
                    if lid in records:
                        records[lid] = records[lid].model_copy(
                            update={
                                "ended_at": datetime.fromisoformat(row["ts"]),
                                "ended_evidence": row["evidence"],
                            }
                        )
                elif ev == "lesson_toggle":
                    lid = row["lesson_id"]
                    if lid in records:
                        records[lid] = records[lid].model_copy(update={"disabled": bool(row["disabled"])})
        return records

    def load_lessons(self, active_only: bool = False, now: datetime | None = None) -> list[ScopedLesson]:
        with self.locked():
            all_lessons = list(self._fold_lessons_unlocked().values())
        if active_only:
            return [lesson for lesson in all_lessons if lesson.is_active(now)]
        return all_lessons

    def next_run_number(self) -> int:
        with self.locked():
            rows = self._read_jsonl(self.audit_log_path)
            max_run = max((int(r.get("run", 0)) for r in rows), default=0)
            return max_run + 1

    def append_review_event(self, entry: ReviewRun) -> ReviewRun:
        with self.locked():
            self._append_jsonl(self.audit_log_path, entry.model_dump(mode="json"))
        return entry

    def load_review_events(self, limit: int | None = None) -> list[ReviewRun]:
        with self.locked():
            rows = self._read_jsonl(self.audit_log_path)
        events = [ReviewRun.model_validate(r) for r in rows]
        return events[-limit:] if limit else events

    def load_graduation(self) -> GraduationState:
        with self.locked():
            if not self.graduation_path.exists():
                return GraduationState(goal=self.config.guardrails.graduation_goal)
            return GraduationState.model_validate(json.loads(self.graduation_path.read_text(encoding="utf-8")))

    def save_graduation(self, state: GraduationState) -> None:
        with self.locked():
            self.graduation_path.write_text(
                json.dumps(state.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

    def record_trace(self, trace: TraceEvent) -> None:
        with self.locked():
            self._append_jsonl(self.traces_path, trace.model_dump(mode="json"))

    def load_traces(self, limit: int = 200) -> list[TraceEvent]:
        with self.locked():
            rows = self._read_jsonl(self.traces_path)
        return [TraceEvent.model_validate(r) for r in rows[-limit:]]
