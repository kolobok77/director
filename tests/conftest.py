"""Shared pytest fixtures for Project Autopilot test suite."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from project_autopilot.config import AutopilotConfig
from project_autopilot.db import AutopilotDB
from project_autopilot.models import RunDispatchResult, TaskRecord
from project_autopilot.profile_store import ProfileStore


class MockRunner:
    """Deterministic fake TaskRunner recording every dispatched prompt."""

    name = "mock"

    def __init__(self, *, should_fail: bool = False) -> None:
        self.should_fail = should_fail
        self.calls: list[tuple[str, str, bool]] = []

    def dispatch(self, task: TaskRecord, prompt: str, *, new_conversation: bool = False) -> RunDispatchResult:
        self.calls.append((task.id, prompt, new_conversation))
        if self.should_fail:
            return RunDispatchResult(
                ok=False,
                runner=self.name,
                action="mock-fail",
                conversation_id=task.conversation_id,
                error="simulated dispatch error",
            )
        return RunDispatchResult(
            ok=True,
            runner=self.name,
            action="mock-send" if task.conversation_id and not new_conversation else "mock-new",
            conversation_id=task.conversation_id or f"conv-{task.id}",
            message="ok",
        )


@pytest.fixture
def autopilot_env(tmp_path: Path):
    data_dir = tmp_path / "data"
    plugin_root = Path(__file__).resolve().parents[1]
    cfg = AutopilotConfig(data_dir=data_dir, plugin_root=plugin_root)
    store = ProfileStore(cfg)
    db = AutopilotDB(cfg.db_path)
    return cfg, store, db


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_demo.py").write_text("def test_ok():\n    assert 1 == 1\n", encoding="utf-8")
    (repo / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "feat: initial repo"], cwd=str(repo), check=True, capture_output=True)
    return repo
