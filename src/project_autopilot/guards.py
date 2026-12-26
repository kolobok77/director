"""Deterministic safety, token-saving, and quality guards for Project Autopilot."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from .config import GuardrailConfig
from .models import DiffStats, utc_now

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z\-_]{25,}\b")),
    ("openai_like_key", re.compile(r"\bsk-[A-Za-z0-9\-_]{20,}\b")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("generic_secret_assign", re.compile(r"(?i)(?:api_key|secret_key|password|bearer_token)\s*[:=]\s*['\"][A-Za-z0-9/\+=_\-]{16,}['\"]")),
)

_DESTRUCTIVE_CMD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("rm_rf_root_or_home", re.compile(r"(?i)\brm\s+-[a-z]*r[a-z]*f[a-z]*\s+(?:/|~|\$HOME|\*|\.\.)(?:\s|$|/)")),
    ("git_force_push", re.compile(r"(?i)\bgit\s+push\b.*(?:--force\b|-f\b|--force-with-lease\b)")),
    ("git_reset_hard", re.compile(r"(?i)\bgit\s+reset\s+--hard\b")),
    ("drop_table_or_db", re.compile(r"(?i)\bDROP\s+(?:TABLE|DATABASE|SCHEMA)\b")),
    ("chmod_777_root", re.compile(r"(?i)\bchmod\s+-R\s+777\s+/")),
)

_JUNK_PATH_PARTS = frozenset({
    "node_modules",
    ".git",
    "dist",
    "build",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".venv",
    "venv",
})

_JUNK_FILENAMES = frozenset({
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "poetry.lock",
    "uv.lock",
    "Cargo.lock",
    "composer.lock",
})

_IMPORTANT_LOG_LINE = re.compile(
    r"(?i)(error|failed|failure|exception|traceback|assert|panic|fatal|syntaxerror|"
    r"typeerror|attributeerror|importerror|modulenotfounderror|collected\s+\d+|"
    r"\b\d+\s+passed\b|\b\d+\s+failed\b|\b\d+\s+error|line\s+\d+|FILE\s+\")"
)

_ANTI_CHEAT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pytest_skip_added", re.compile(r"^\+.*@pytest\.mark\.skip")),
    ("unittest_skip_added", re.compile(r"^\+.*@unittest\.skip")),
    ("type_ignore_added", re.compile(r"^\+.*#\s*type:\s*ignore\b")),
    ("eslint_disable_added", re.compile(r"^\+.*eslint-disable")),
    ("assert_removed", re.compile(r"^-(?!-).*\bassert\b")),
)


@dataclass(frozen=True)
class GuardVerdict:
    allowed: bool
    reason: str = ""
    code: str = ""


@dataclass(frozen=True)
class CompressionResult:
    compressed: bool
    text: str
    raw_chars: int
    compressed_chars: int
    archive_path: str | None = None


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def stable_args_hash(tool_name: str, args: dict) -> str:
    normalized = repr(sorted((str(k), str(v)) for k, v in args.items()))
    return hashlib.sha256(f"{tool_name}:{normalized}".encode("utf-8")).hexdigest()[:16]


def error_signature(error_text: str) -> str:
    """Normalize noisy paths/numbers/line counts to detect repeating identical errors."""
    cleaned = strip_ansi(error_text or "").strip().lower()
    cleaned = re.sub(r"0x[0-9a-f]+", "0xADDR", cleaned)
    cleaned = re.sub(r"\b\d+\.\d+s\b", "Ts", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return hashlib.sha256(cleaned[:400].encode("utf-8")).hexdigest()[:12]


def compress_command_output(
    raw_output: str,
    *,
    logs_dir: Path | None = None,
    guardrails: GuardrailConfig | None = None,
    tag: str = "cmd",
) -> CompressionResult:
    """Compress verbose tool output while archiving the raw log for inspection."""
    cfg = guardrails or GuardrailConfig()
    clean = strip_ansi(raw_output)
    raw_len = len(clean)
    lines = clean.splitlines()
    if len(lines) <= cfg.output_compress_lines and raw_len <= cfg.output_compress_chars:
        return CompressionResult(compressed=False, text=raw_output, raw_chars=raw_len, compressed_chars=raw_len)

    archive_path: str | None = None
    if logs_dir is not None:
        logs_dir.mkdir(parents=True, exist_ok=True)
        stamp = utc_now().strftime("%Y%m%d-%H%M%S-%f")
        target = logs_dir / f"{tag}-{stamp}.log"
        target.write_text(clean, encoding="utf-8")
        archive_path = str(target)

    head = lines[:10]
    tail = lines[-15:]
    important: list[str] = []
    seen_lines: set[str] = set()
    for line in lines[10:-15]:
        if _IMPORTANT_LOG_LINE.search(line):
            key = line.strip()[:160]
            if key and key not in seen_lines:
                seen_lines.add(key)
                important.append(line[:240])
        if len(important) >= 45:
            break

    sections = [
        f"[autopilot compressed: {len(lines)} lines / {raw_len} chars"
        + (f"; full log: {archive_path}" if archive_path else "")
        + "]",
        "--- HEAD ---",
        *head,
    ]
    if important:
        sections.extend(["--- KEY ERRORS / SUMMARY ---", *important])
    omitted = max(0, len(lines) - len(head) - len(tail) - len(important))
    if omitted > 0:
        sections.append(f"... ({omitted} verbose lines omitted) ...")
    sections.extend(["--- TAIL ---", *tail])

    compressed_text = "\n".join(sections)
    if len(compressed_text) > raw_len:
        return CompressionResult(compressed=False, text=raw_output, raw_chars=raw_len, compressed_chars=raw_len)
    return CompressionResult(
        compressed=True,
        text=compressed_text,
        raw_chars=raw_len,
        compressed_chars=len(compressed_text),
        archive_path=archive_path,
    )


def check_secrets_and_destructive(
    tool_name: str,
    args: dict,
) -> GuardVerdict:
    """Block secret leaks in file writes/commands and destructive shell commands."""
    if tool_name == "run_command":
        cmd = str(args.get("CommandLine") or args.get("command") or "")
        for code, pattern in _DESTRUCTIVE_CMD_PATTERNS:
            if pattern.search(cmd):
                return GuardVerdict(
                    allowed=False,
                    code=f"destructive:{code}",
                    reason=f"Blocked potentially destructive command ({code}). Request explicit operator confirmation.",
                )
        for code, pattern in _SECRET_PATTERNS:
            if pattern.search(cmd):
                return GuardVerdict(
                    allowed=False,
                    code=f"secret:{code}",
                    reason=f"Blocked command containing potential secret ({code}). Use environment variables or credential cards.",
                )
        return GuardVerdict(allowed=True)

    # File write/edit tools
    content_fields = ("CodeContent", "ReplacementContent", "content", "new_str")
    combined = "\n".join(str(args.get(k, "")) for k in content_fields if args.get(k))
    for code, pattern in _SECRET_PATTERNS:
        if pattern.search(combined):
            return GuardVerdict(
                allowed=False,
                code=f"secret:{code}",
                reason=f"Blocked write containing potential hardcoded secret ({code}). Store secrets outside source control.",
            )
    return GuardVerdict(allowed=True)


def check_junk_read(
    file_path: str,
    recent_reads: list[str] | None = None,
    guardrails: GuardrailConfig | None = None,
) -> GuardVerdict:
    """Prevent wasting context tokens on lockfiles, build artifacts, or repeated full reads."""
    cfg = guardrails or GuardrailConfig()
    p = Path(file_path)
    if p.name in _JUNK_FILENAMES:
        return GuardVerdict(
            allowed=False,
            code="junk_lockfile",
            reason=f"Skipped reading lockfile {p.name!r} to protect token budget. Use targeted grep or package manifests instead.",
        )
    if any(part in _JUNK_PATH_PARTS for part in p.parts):
        return GuardVerdict(
            allowed=False,
            code="junk_directory",
            reason=f"Blocked reading generated/vendor path {file_path!r} to save context tokens.",
        )
    if p.exists() and p.is_file() and p.stat().st_size > cfg.large_file_bytes:
        return GuardVerdict(
            allowed=False,
            code="large_file",
            reason=f"File {p.name!r} exceeds {cfg.large_file_bytes} bytes; read a bounded line range or search it first.",
        )
    if recent_reads:
        repeat_count = sum(1 for item in recent_reads if item == str(p))
        if repeat_count >= cfg.junk_read_repeat_limit:
            return GuardVerdict(
                allowed=False,
                code="repeated_read",
                reason=f"File {p.name!r} was already read {repeat_count} times recently without changes. Reuse prior context or specify narrow lines.",
            )
    return GuardVerdict(allowed=True)


def detect_doom_loop(
    recent_events: list[dict],
    guardrails: GuardrailConfig | None = None,
) -> GuardVerdict:
    """Detect repeated failing tool calls or oscillating edits on the same file."""
    cfg = guardrails or GuardrailConfig()
    error_counts: dict[tuple[str, str, str], int] = {}
    edit_counts: dict[str, int] = {}

    for ev in recent_events:
        tool = str(ev.get("tool_name", ""))
        if ev.get("is_error") and ev.get("error_text"):
            sig = error_signature(str(ev["error_text"]))
            key = (tool, str(ev.get("args_hash", "")), sig)
            error_counts[key] = error_counts.get(key, 0) + 1
            if error_counts[key] >= cfg.doom_loop_error_threshold:
                return GuardVerdict(
                    allowed=False,
                    code="doom_loop_error",
                    reason=(
                        f"Doom-loop detected: {tool} failed {error_counts[key]} times with the same error signature. "
                        "Pause, re-examine root cause, or escalate to operator."
                    ),
                )
        fp = ev.get("file_path")
        if fp and tool in ("write_to_file", "replace_file_content", "edit_file"):
            fp_s = str(fp)
            edit_counts[fp_s] = edit_counts.get(fp_s, 0) + 1
            if edit_counts[fp_s] >= cfg.doom_loop_edit_threshold:
                return GuardVerdict(
                    allowed=False,
                    code="doom_loop_edit",
                    reason=(
                        f"Doom-loop detected: {fp_s} was edited {edit_counts[fp_s]} times recently without completing verification. "
                        "Step back and rethink the approach."
                    ),
                )
    return GuardVerdict(allowed=True)


def check_silent_failure_and_anti_cheating(
    diff: DiffStats,
    last_test_output: str = "",
) -> GuardVerdict:
    """Catch silent failures (0 tests run, empty diff) and anti-cheating edits (skip/removed assert)."""
    if re.search(r"(?i)\bcollected\s+0\s+items\b|\bran\s+0\s+tests\b", last_test_output):
        return GuardVerdict(
            allowed=False,
            code="zero_tests_collected",
            reason="Verification collected 0 tests. Confirm test discovery and run real assertions before finishing.",
        )

    findings: list[str] = []
    for line in diff.raw_diff.splitlines():
        for code, pattern in _ANTI_CHEAT_PATTERNS:
            if pattern.search(line):
                findings.append(code)
                break
    if findings:
        unique = ", ".join(sorted(set(findings)))
        return GuardVerdict(
            allowed=False,
            code="anti_cheating",
            reason=f"Detected potential test/check bypass in diff ({unique}). Fix root cause instead of weakening checks.",
        )
    return GuardVerdict(allowed=True)


def check_blast_radius(
    diff: DiffStats,
    guardrails: GuardrailConfig | None = None,
) -> GuardVerdict:
    """Pause when a task modifies unexpectedly many files or lines."""
    cfg = guardrails or GuardrailConfig()
    if len(diff.files_changed) > cfg.blast_radius_max_files:
        return GuardVerdict(
            allowed=False,
            code="blast_radius_files",
            reason=(
                f"Blast-radius exceeded: {len(diff.files_changed)} files changed "
                f"(limit {cfg.blast_radius_max_files}). Confirm scope with operator."
            ),
        )
    if diff.total_lines > cfg.blast_radius_max_lines:
        return GuardVerdict(
            allowed=False,
            code="blast_radius_lines",
            reason=(
                f"Blast-radius exceeded: {diff.total_lines} lines changed "
                f"(limit {cfg.blast_radius_max_lines}). Split the task or confirm scope."
            ),
        )
    return GuardVerdict(allowed=True)
