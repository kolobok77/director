"""Tests for Watchdog graduation, pre-delivery recheck, and all 3 environment adapters."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from project_autopilot.models import ProjectProfile, TaskRecord
from project_autopilot.remote_sync import (
    generate_remote_mcp_config,
    generate_systemd_units,
    sync_workspace_for_remote,
)
from project_autopilot.runner import AgentAPIRunner, AgyCLIRunner, SDKRunner
from project_autopilot.watchdog import WatchdogEngine
from conftest import MockRunner


def test_learning_graduation_and_delegate(autopilot_env, git_repo: Path) -> None:
    cfg, store, db = autopilot_env
    cfg.guardrails.graduation_milestones = (2, 3)
    cfg.guardrails.graduation_goal = 3
    ws = str(git_repo)
    db.upsert_project(ProjectProfile(workspace_path=ws, name="repo", mode="learning"))
    runner = MockRunner()
    engine = WatchdogEngine(cfg, db, store, runner=runner)
    now = datetime.now(timezone.utc)

    t1 = db.create_task(
        TaskRecord(id="t1", workspace_path=ws, title="First", status="stopped", stopped_at=now - timedelta(minutes=10))
    )
    # In learning mode, tick proposes instead of dispatching.
    tick1 = engine.tick(workspace_path=ws, now=now)
    assert tick1["actions"][0]["action"] == "proposed_review"
    assert runner.calls == []
    run1 = tick1["actions"][0]["run"]

    # Approving dispatches immediately.
    rev1 = engine.handle_review_decision(run_number=run1, decision="approve", now=now)
    assert rev1["dispatch"]["action"] == "dispatched"
    assert len(runner.calls) == 1

    # Second review hits milestone=2 and records scoped lesson on correction.
    t2 = db.create_task(
        TaskRecord(id="t2", workspace_path=ws, title="Second", status="stopped", stopped_at=now - timedelta(minutes=10))
    )
    tick2 = engine.tick(workspace_path=ws, now=now)
    run2 = tick2["actions"][0]["run"]
    rev2 = engine.handle_review_decision(
        run_number=run2,
        decision="correct",
        operator_words="Never skip integration checks on release branches.",
        now=now,
    )
    assert rev2["milestone_reached"] == 2
    assert rev2["lesson_id"] is not None

    # Delegate bypasses learning mode immediately.
    t3 = db.create_task(
        TaskRecord(id="t3", workspace_path=ws, title="Urgent", status="stopped", stopped_at=now - timedelta(seconds=5))
    )
    delegated = engine.delegate_task(t3.id, now=now)
    assert delegated["action"] == "dispatched"


def test_stale_heartbeat_and_pre_delivery_recheck(autopilot_env, git_repo: Path) -> None:
    cfg, store, db = autopilot_env
    ws = str(git_repo)
    db.upsert_project(ProjectProfile(workspace_path=ws, name="repo", mode="auto"))
    runner = MockRunner()
    engine = WatchdogEngine(cfg, db, store, runner=runner)
    now = datetime.now(timezone.utc)

    db.create_task(
        TaskRecord(
            id="stale-1",
            workspace_path=ws,
            title="Stuck",
            status="running",
            heartbeat_at=now - timedelta(hours=1),
        )
    )
    res = engine.tick(workspace_path=ws, now=now)
    assert res["stale_recovered"] == ["stale-1"]

    # If user just typed, pre-delivery recheck aborts dispatch.
    db.create_task(
        TaskRecord(
            id="race-1",
            workspace_path=ws,
            title="User typing",
            status="stopped",
            stopped_at=now - timedelta(minutes=10),
            last_user_input_at=now - timedelta(seconds=5),
        )
    )
    ok, reason = engine._pre_delivery_recheck("race-1", now, interval_minutes=5)
    assert not ok and reason == "recent_user_input"


def test_runners_agentapi_agy_cli_and_sdk_lazy_fallback(tmp_path: Path) -> None:
    task = TaskRecord(id="t-run", workspace_path=str(tmp_path), title="Run", conversation_id="conv-9")

    with patch("subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess([], 0, stdout="sent", stderr="")
        res_api = AgentAPIRunner().dispatch(task, "continue please")
        assert res_api.ok and res_api.action == "send-message"
        assert mock_run.call_args[0][0][:3] == ["agentapi", "send-message", "conv-9"]

        res_cli = AgyCLIRunner().dispatch(task, "continue please")
        assert res_cli.ok and res_cli.action == "headless-resume"
        assert mock_run.call_args[0][0][0] == "agy"

    # Without optional google-antigravity extra installed, SDKRunner fails gracefully.
    res_sdk = SDKRunner(str(tmp_path)).dispatch(task, "hi")
    assert not res_sdk.ok and "project-autopilot[sdk]" in (res_sdk.error or "")


def test_remote_sync_stdlib_hook_systemd_and_remote_mcp(autopilot_env, git_repo: Path, tmp_path: Path) -> None:
    cfg, store, db = autopilot_env
    synced = sync_workspace_for_remote(git_repo, cfg, store, db, copy_skills=True)
    hook_script = Path(str(synced["hook_script"]))
    assert hook_script.exists()
    assert (git_repo / ".agents" / "hooks.json").exists()
    assert (git_repo / ".agents" / "rules" / "autopilot-learned.md").exists()
    assert (git_repo / ".agents" / "rules" / "director.md").exists()
    assert synced["director_rule_path"] == str(git_repo / ".agents" / "rules" / "director.md")
    assert "autopilot-run" in synced["skills_copied"]
    assert "project-director.md" in synced["agents_copied"]
    assert "code-reviewer.md" in synced["agents_copied"]
    assert (git_repo / ".agents" / "agents" / "project-director.md").exists()

    # Execute exported remote hook with plain stdlib (isolated env, -I flag).
    proc = subprocess.run(
        [sys.executable, "-I", str(hook_script)],
        input=json.dumps(
            {
                "hookEventName": "PreToolUse",
                "toolCall": {"name": "run_command", "args": {"CommandLine": "git push --force origin main"}},
            }
        ),
        text=True,
        capture_output=True,
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out["decision"] == "deny"

    units = generate_systemd_units(workspace_path=git_repo, output_dir=tmp_path / "systemd", data_dir=cfg.data_dir)
    assert "ExecStart=" in Path(units["daemon_unit"]).read_text(encoding="utf-8")
    assert "streamable-http" in Path(units["mcp_unit"]).read_text(encoding="utf-8")

    remote_mcp = generate_remote_mcp_config("https://mcp.example.com/mcp")
    srv = remote_mcp["mcpServers"]["autopilot-remote"]
    assert srv["url"] == "https://mcp.example.com/mcp"
    assert srv["headers"]["Authorization"] == "Bearer ${AUTOPILOT_MCP_TOKEN}"
