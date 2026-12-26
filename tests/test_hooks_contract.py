"""End-to-end subprocess tests for scripts/hook_runner.py strict camelCase protojson contract."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from project_autopilot.models import TaskRecord


def _run_hook(plugin_root: Path, data_dir: Path, payload: dict) -> dict:
    env = {**os.environ, "AUTOPILOT_DATA_DIR": str(data_dir)}
    proc = subprocess.run(
        [sys.executable, str(plugin_root / "scripts" / "hook_runner.py")],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    return json.loads(proc.stdout)


def test_hooks_session_start_pre_post_and_stop(autopilot_env, git_repo: Path) -> None:
    cfg, _, db = autopilot_env
    plugin_root = cfg.plugin_root
    ws = str(git_repo)

    task = db.create_task(
        TaskRecord(
            id="t-hook",
            workspace_path=ws,
            title="Diagnose bug",
            status="running",
            phase="diagnosis",
            conversation_id="conv-hook",
            verification_command="pytest",
        )
    )

    # 1. SessionStart injects systemMessage step.
    start_out = _run_hook(
        plugin_root,
        cfg.data_dir,
        {"hookEventName": "SessionStart", "workspacePaths": [ws], "conversationId": "conv-hook"},
    )
    assert "injectSteps" in start_out
    assert "systemMessage" in start_out["injectSteps"][0]

    # 2. PreToolUse Phase Gate denies edits in diagnosis phase.
    deny_phase = _run_hook(
        plugin_root,
        cfg.data_dir,
        {
            "hookEventName": "PreToolUse",
            "workspacePaths": [ws],
            "conversationId": "conv-hook",
            "toolCall": {"name": "write_to_file", "args": {"TargetFile": str(git_repo / "app.py"), "CodeContent": "x=1"}},
        },
    )
    assert deny_phase["decision"] == "deny"
    assert "Phase Gate" in deny_phase["reason"]

    # 3. PreToolUse Secret Guard denies hardcoded key even in implementation phase.
    db.update_task(task.id, phase="implementation")
    fake_secret = "ghp_" + "A" * 24
    deny_secret = _run_hook(
        plugin_root,
        cfg.data_dir,
        {
            "hookEventName": "PreToolUse",
            "workspacePaths": [ws],
            "conversationId": "conv-hook",
            "toolCall": {"name": "write_to_file", "args": {"TargetFile": str(git_repo / "app.py"), "CodeContent": fake_secret}},
        },
    )
    assert deny_secret["decision"] == "deny"
    assert "secret" in deny_secret["reason"].lower()

    # 4. PreToolUse File Claim conflict check denies editing file claimed by another owner.
    db.claim_files(ws, "other-worker", ["app.py"], task_id="other-task")
    deny_claim = _run_hook(
        plugin_root,
        cfg.data_dir,
        {
            "hookEventName": "PreToolUse",
            "workspacePaths": [ws],
            "conversationId": "conv-hook",
            "toolCall": {"name": "replace_file_content", "args": {"TargetFile": str(git_repo / "app.py"), "ReplacementContent": "pass"}},
        },
    )
    assert deny_claim["decision"] == "deny"
    assert "File Claim" in deny_claim["reason"]

    # 5. PostToolUse compresses long command output via overwriteResult.
    verbose = "\n".join(f"verbose log line {i} " + ("z" * 40) for i in range(150)) + "\nERROR: boom"
    post_out = _run_hook(
        plugin_root,
        cfg.data_dir,
        {
            "hookEventName": "PostToolUse",
            "workspacePaths": [ws],
            "conversationId": "conv-hook",
            "toolCall": {"name": "run_command", "args": {"CommandLine": "pytest"}},
            "result": verbose,
            "error": "exit status 1",
        },
    )
    assert "overwriteResult" in post_out
    assert "ERROR: boom" in post_out["overwriteResult"]

    # 6. Stop with NO_TOOL_CALL forces continuation when verification failed.
    stop_cont = _run_hook(
        plugin_root,
        cfg.data_dir,
        {
            "hookEventName": "Stop",
            "workspacePaths": [ws],
            "conversationId": "conv-hook",
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
            "continuationActive": False,
        },
    )
    assert stop_cont["decision"] == "continue"

    # 7. Stop with MAX_INVOCATIONS marks task stopped.
    _run_hook(
        plugin_root,
        cfg.data_dir,
        {
            "hookEventName": "Stop",
            "workspacePaths": [ws],
            "conversationId": "conv-hook",
            "terminationReason": "MAX_INVOCATIONS",
            "fullyIdle": True,
        },
    )
    assert db.get_task(task.id).status == "stopped"

    # 8. Stop with USER_CANCELED marks task paused_by_user.
    db.update_task(task.id, status="running")
    _run_hook(
        plugin_root,
        cfg.data_dir,
        {
            "hookEventName": "Stop",
            "workspacePaths": [ws],
            "conversationId": "conv-hook",
            "terminationReason": "USER_CANCELED",
            "fullyIdle": True,
        },
    )
    assert db.get_task(task.id).status == "paused_by_user"
