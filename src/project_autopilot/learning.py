"""Project scanning, Git history mining, safe habit discovery, Error->Fix mining, and 24KB rules sync."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from .config import MAX_RULES_BYTES
from .db import AutopilotDB
from .git_worktree import GitWorktreeManager
from .models import AutonomyMode, ProjectProfile, ScopedLesson, utc_now
from .profile_store import ProfileStore

_INJECTION_PATTERNS = re.compile(
    r"(?i)(ignore\s+(?:all\s+)?previous\s+instructions|"
    r"system\s*prompt|"
    r"you\s+are\s+now|"
    r"run\s+rm\s+-rf|"
    r"exfiltrate|"
    r"override\s+safety|"
    r"<\s*/?\s*system\s*>)"
)


def _sanitize_untrusted_text(text: str, max_len: int = 240) -> str:
    """Strip control markers and prompt-injection imperatives from scanned transcripts/commits."""
    cleaned = re.sub(r"[\r\n\t]+", " ", text or "").strip()
    cleaned = _INJECTION_PATTERNS.sub("[redacted-directive]", cleaned)
    return cleaned[:max_len]


def scan_workspace(
    workspace_path: str | Path,
    mode: AutonomyMode = "learning",
) -> ProjectProfile:
    """Detect repository stack and test/lint/build commands from manifests."""
    ws = Path(workspace_path).resolve()
    stack: list[str] = []
    test_cmd: str | None = None
    lint_cmd: str | None = None
    build_cmd: str | None = None

    if (ws / "pyproject.toml").exists():
        stack.append("python")
        content = (ws / "pyproject.toml").read_text(encoding="utf-8", errors="ignore")
        if "pytest" in content or (ws / "tests").exists():
            test_cmd = "pytest"
        if "ruff" in content:
            lint_cmd = "ruff check ."
        build_cmd = build_cmd or "python3 -m build"
    elif (ws / "requirements.txt").exists() or any(ws.glob("*.py")):
        stack.append("python")
        if (ws / "tests").exists():
            test_cmd = "pytest"

    if (ws / "package.json").exists():
        stack.append("node")
        try:
            pkg = json.loads((ws / "package.json").read_text(encoding="utf-8"))
            scripts = pkg.get("scripts", {}) if isinstance(pkg, dict) else {}
            if "test" in scripts and test_cmd is None:
                test_cmd = "npm test"
            if "lint" in scripts and lint_cmd is None:
                lint_cmd = "npm run lint"
            if "build" in scripts and build_cmd is None:
                build_cmd = "npm run build"
            deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
            if "typescript" in deps:
                stack.append("typescript")
            if "react" in deps:
                stack.append("react")
        except (json.JSONDecodeError, OSError):
            pass

    if (ws / "Cargo.toml").exists():
        stack.append("rust")
        test_cmd = test_cmd or "cargo test"
        lint_cmd = lint_cmd or "cargo clippy"
        build_cmd = build_cmd or "cargo build"

    if (ws / "go.mod").exists():
        stack.append("go")
        test_cmd = test_cmd or "go test ./..."
        lint_cmd = lint_cmd or "go vet ./..."
        build_cmd = build_cmd or "go build ./..."

    if (ws / "Dockerfile").exists():
        stack.append("docker")
    if (ws / ".github" / "workflows").exists():
        stack.append("github-actions")

    git = GitWorktreeManager(ws)
    last_sha = git.head_sha() if git.is_git_repo() else None
    return ProjectProfile(
        workspace_path=str(ws),
        name=ws.name,
        tech_stack=sorted(set(stack)),
        test_command=test_cmd,
        lint_command=lint_cmd,
        build_command=build_cmd,
        mode=mode,
        last_learned_commit=last_sha,
    )


def learn_from_git_history(
    workspace_path: str | Path,
    profile_store: ProfileStore,
    db: AutopilotDB,
    limit: int = 30,
) -> list[ScopedLesson]:
    """Mine recent Git commits to extract conventional-commit and fix patterns safely."""
    ws = Path(workspace_path).resolve()
    git = GitWorktreeManager(ws)
    commits = git.recent_commits(limit=limit)
    if not commits:
        return []

    existing_ids = {l.id for l in profile_store.load_lessons()}
    conventional_prefixes = Counter()
    fix_subjects: list[str] = []

    for c in commits:
        subj = _sanitize_untrusted_text(c["subject"])
        m = re.match(r"^(feat|fix|chore|refactor|docs|test|perf|ci)(\([^)]+\))?:", subj)
        if m:
            conventional_prefixes[m.group(1)] += 1
        if re.match(r"(?i)^(fix|revert)\b", subj):
            fix_subjects.append(subj)

    created: list[ScopedLesson] = []
    if sum(conventional_prefixes.values()) >= max(2, len(commits) // 3):
        lid = f"git-conv-{hashlib.sha256(str(ws).encode()).hexdigest()[:6]}"
        if lid not in existing_ids:
            top = ", ".join(k for k, _ in conventional_prefixes.most_common(4))
            lesson = ScopedLesson(
                id=lid,
                kind="project_decision",
                scope="project",
                target=str(ws),
                operator_words=f"Observed {sum(conventional_prefixes.values())}/{len(commits)} conventional commits ({top}).",
                interpretation=f"Follow Conventional Commits style ({top}) for commits in {ws.name}.",
                reason="Inferred from repository commit history (data-only scan).",
                applies_when=f"Creating commits in {ws.name}.",
                auto_discovered=True,
                confidence=0.78,
            )
            profile_store.record_lesson(lesson, append_qa=False)
            db.index_lesson(lesson)
            created.append(lesson)

    if len(fix_subjects) >= 2:
        sample = "; ".join(fix_subjects[:3])
        lid = f"git-fix-{hashlib.sha256((str(ws) + sample).encode()).hexdigest()[:6]}"
        if lid not in existing_ids:
            lesson = ScopedLesson(
                id=lid,
                kind="project_decision",
                scope="project",
                target=str(ws),
                operator_words=f"Recent fix/revert commits: {sample}",
                interpretation="Prioritize regression tests when touching areas with frequent recent fixes.",
                reason="Inferred from repeated fix/revert commits in Git history.",
                applies_when=f"Editing modules referenced in recent fixes in {ws.name}.",
                auto_discovered=True,
                confidence=0.70,
            )
            profile_store.record_lesson(lesson, append_qa=False)
            db.index_lesson(lesson)
            created.append(lesson)

    return created


def scan_recent_habits(
    workspace_path: str | Path,
    profile_store: ProfileStore,
    db: AutopilotDB,
    transcript_texts: list[str] | None = None,
) -> list[dict[str, str | bool | None]]:
    """Prompt-injection-safe Habit Scanner (data-only). Returns up to 12 candidate rules."""
    ws = Path(workspace_path).resolve()
    existing_interpretations = {l.interpretation.lower() for l in profile_store.load_lessons()}
    candidates: list[dict[str, str | bool | None]] = []

    raw_blobs: list[str] = []
    for text in (transcript_texts or []):
        raw_blobs.append(_sanitize_untrusted_text(text, max_len=4000))
    git = GitWorktreeManager(ws)
    for c in git.recent_commits(limit=30):
        raw_blobs.append(_sanitize_untrusted_text(c["subject"], max_len=240))

    combined = "\n".join(raw_blobs).lower()
    heuristics: list[tuple[str, str, str, str]] = [
        ("pytest", "project", "Run pytest before closing changes", "Observed recurring pytest usage in history."),
        ("ruff", "project", "Run ruff lint checks on edits", "Observed recurring ruff references in history."),
        ("mypy", "project", "Check types with mypy before finishing", "Observed recurring mypy references in history."),
        ("npm test", "project", "Run npm test to verify changes", "Observed recurring npm test usage in history."),
        ("conventional", "project", "Use Conventional Commits prefixes", "Observed structured commit prefixes."),
        ("worktree", "general", "Isolate parallel tasks in git worktrees", "Observed preference for worktree isolation."),
        ("branch", "general", "Keep changes off main in feature branches", "Observed branch-based workflow references."),
        ("draft pr", "general", "Open draft pull requests for review", "Observed draft PR workflow references."),
        ("rollback", "general", "Document rollback step before deploy changes", "Observed rollback mentions in recent work."),
    ]
    for needle, scope, rule_text, observation in heuristics:
        if needle in combined and rule_text.lower() not in existing_interpretations:
            candidates.append(
                {
                    "scope": scope,
                    "target": str(ws) if scope == "project" else None,
                    "lesson": rule_text,
                    "observation": observation,
                    "auto_discovered": True,
                }
            )
        if len(candidates) >= 12:
            break

    return candidates


def process_tool_telemetry(
    *,
    workspace_path: str,
    tool_name: str,
    command_line: str | None,
    file_path: str | None,
    error_text: str | None,
    is_error: bool,
    db: AutopilotDB,
    profile_store: ProfileStore,
) -> ScopedLesson | None:
    """Detect Error -> Edit -> Success sequences and record a durable bug-fix lesson."""
    if tool_name != "run_command" or is_error or not command_line:
        return None
    recent = db.recent_telemetry(workspace_path, limit=12)
    last_failure = None
    edited_files: list[str] = []
    for ev in recent:
        if ev["tool_name"] in ("write_to_file", "replace_file_content", "edit_file") and ev.get("file_path"):
            edited_files.append(str(ev["file_path"]))
        if ev["tool_name"] == "run_command" and ev["is_error"] and ev.get("command_line") == command_line:
            last_failure = ev
            break
    if not last_failure or not edited_files:
        return None

    err_snippet = _sanitize_untrusted_text(str(last_failure.get("error_text") or "command failed"), max_len=160)
    files_str = ", ".join(sorted(set(edited_files))[:3])
    digest = hashlib.sha256(f"{workspace_path}:{command_line}:{err_snippet}:{files_str}".encode()).hexdigest()[:8]
    lid = f"fix-{digest}"
    existing_ids = {l.id for l in profile_store.load_lessons()}
    if lid in existing_ids:
        return None

    lesson = ScopedLesson(
        id=lid,
        kind="project_decision",
        scope="project",
        target=str(Path(workspace_path).resolve()),
        operator_words=f"Auto-captured Error->Fix: `{command_line[:80]}` failed ({err_snippet}), then passed after editing {files_str}.",
        interpretation=f"When `{command_line[:60]}` fails with similar error, inspect {files_str} first.",
        reason="Automatically inferred from PostToolUse Error->Edit->Pass sequence.",
        applies_when=f"Running `{command_line[:60]}` or editing {files_str}.",
        auto_discovered=True,
        confidence=0.72,
    )
    profile_store.record_lesson(lesson, append_qa=False)
    db.index_lesson(lesson)
    return lesson


def sync_learned_rules(
    workspace_path: str | Path,
    profile_store: ProfileStore,
    db: AutopilotDB,
    max_bytes: int = MAX_RULES_BYTES,
) -> dict[str, str | int]:
    """Export active durable lessons to <workspace>/.agents/rules/autopilot-learned.md (<= 24,000 bytes)."""
    ws = Path(workspace_path).resolve()
    now = utc_now()
    all_lessons = profile_store.load_lessons(active_only=False, now=now)
    db.rebuild_lessons_index(all_lessons)

    eligible: list[ScopedLesson] = []
    for lesson in all_lessons:
        if not lesson.is_durable or not lesson.is_active(now):
            continue
        if lesson.scope == "project" and lesson.target:
            target_resolved = str(Path(lesson.target).resolve()) if lesson.target.startswith("/") else lesson.target
            if target_resolved not in (str(ws), ws.name):
                continue
        eligible.append(lesson)

    # Sort highest confidence and usage first, with manual rules above auto-discovered ones.
    eligible.sort(key=lambda l: (int(not l.auto_discovered), l.confidence, l.hit_count, l.created_at), reverse=True)

    header = (
        "# Project Autopilot — Learned Rules\n\n"
        "> Auto-generated from active durable lessons in `profile/lessons.jsonl`. "
        "Edit via `/autopilot-learn` or `autopilot_end_lesson`.\n\n"
    )
    chunks: list[str] = [header]
    used_bytes = len(header.encode("utf-8"))
    included_count = 0
    cap = min(max_bytes, MAX_RULES_BYTES)

    for lesson in eligible:
        scope_tag = f"{lesson.scope}:{Path(lesson.target).name}" if lesson.target else lesson.scope
        block = (
            f"- **[{lesson.id}]** (`{lesson.kind}`, `{scope_tag}`): {lesson.interpretation}\n"
            f"  - *Applies when:* {lesson.applies_when}\n"
        )
        block_bytes = len(block.encode("utf-8"))
        if used_bytes + block_bytes > cap:
            break
        chunks.append(block)
        used_bytes += block_bytes
        included_count += 1

    rules_file = ws / ".agents" / "rules" / "autopilot-learned.md"
    rules_file.parent.mkdir(parents=True, exist_ok=True)
    rules_file.write_text("".join(chunks), encoding="utf-8")
    return {
        "rules_path": str(rules_file),
        "included_lessons": included_count,
        "bytes_written": used_bytes,
    }
