"""Tests for output compression, secrets/destructive guard, junk-read, doom-loop, anti-cheating, and blast-radius."""

from __future__ import annotations

from pathlib import Path

from project_autopilot.config import GuardrailConfig
from project_autopilot.guards import (
    check_blast_radius,
    check_junk_read,
    check_secrets_and_destructive,
    check_silent_failure_and_anti_cheating,
    compress_command_output,
    detect_doom_loop,
)
from project_autopilot.models import DiffStats


def test_compress_command_output_saves_over_50_percent(tmp_path: Path) -> None:
    lines = ["running verbose build step " + str(i) + " " + ("x" * 60) for i in range(250)]
    lines[120] = "ERROR: AssertionError in tests/test_auth.py:42"
    lines[-1] = "FAILED tests/test_auth.py::test_token - 1 failed, 12 passed"
    raw = "\n".join(lines)
    res = compress_command_output(raw, logs_dir=tmp_path / "logs", tag="pytest")
    assert res.compressed is True
    assert res.compressed_chars < res.raw_chars * 0.5
    assert "AssertionError" in res.text
    assert res.archive_path and Path(res.archive_path).exists()


def test_secrets_and_destructive_guard() -> None:
    assert not check_secrets_and_destructive("run_command", {"CommandLine": "rm -rf /"}).allowed
    assert not check_secrets_and_destructive("run_command", {"CommandLine": "git push --force origin main"}).allowed
    assert not check_secrets_and_destructive("run_command", {"CommandLine": "DROP TABLE users;"}).allowed
    fake_key = "AKIA" + "0123456789ABCDEF"
    assert not check_secrets_and_destructive("write_to_file", {"CodeContent": f"KEY = '{fake_key}'"}).allowed
    assert check_secrets_and_destructive("run_command", {"CommandLine": "pytest -q"}).allowed


def test_junk_read_guard(tmp_path: Path) -> None:
    assert not check_junk_read("/repo/package-lock.json").allowed
    assert not check_junk_read("/repo/node_modules/react/index.js").allowed
    big = tmp_path / "big.txt"
    big.write_text("a" * 5000, encoding="utf-8")
    assert not check_junk_read(str(big), guardrails=GuardrailConfig(large_file_bytes=1024)).allowed
    normal = tmp_path / "app.py"
    normal.write_text("x = 1\n", encoding="utf-8")
    assert check_junk_read(str(normal), recent_reads=[str(normal)]).allowed
    assert not check_junk_read(str(normal), recent_reads=[str(normal), str(normal)]).allowed


def test_doom_loop_detector() -> None:
    repeated = [
        {"tool_name": "run_command", "args_hash": "abc", "is_error": 1, "error_text": "ModuleNotFoundError: foo"},
        {"tool_name": "run_command", "args_hash": "abc", "is_error": 1, "error_text": "ModuleNotFoundError: foo"},
        {"tool_name": "run_command", "args_hash": "abc", "is_error": 1, "error_text": "ModuleNotFoundError: foo"},
    ]
    v = detect_doom_loop(repeated)
    assert not v.allowed and v.code == "doom_loop_error"

    edits = [{"tool_name": "replace_file_content", "file_path": "a.py", "is_error": 0} for _ in range(5)]
    v2 = detect_doom_loop(edits)
    assert not v2.allowed and v2.code == "doom_loop_edit"


def test_silent_failure_anti_cheating_and_blast_radius() -> None:
    assert not check_silent_failure_and_anti_cheating(DiffStats(), "collected 0 items").allowed
    bad_diff = DiffStats(
        files_changed=["tests/test_a.py"],
        insertions=2,
        deletions=1,
        raw_diff="-    assert result == 42\n+@pytest.mark.skip\n",
    )
    assert not check_silent_failure_and_anti_cheating(bad_diff, "1 passed").allowed

    big_diff = DiffStats(files_changed=[f"f{i}.py" for i in range(15)], insertions=600, deletions=10)
    assert not check_blast_radius(big_diff).allowed
    assert check_blast_radius(DiffStats(files_changed=["a.py"], insertions=10, deletions=5)).allowed
