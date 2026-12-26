"""Tests for Git bootstrap, isolated git worktrees, .worktreeinclude, WIP checkpoints, and file claims."""

from __future__ import annotations

from pathlib import Path

import pytest

from project_autopilot.git_worktree import GitWorktreeManager


def test_init_git_repo_and_worktree_include(tmp_path: Path, git_repo: Path) -> None:
    plain = tmp_path / "plain_proj"
    gm_plain = GitWorktreeManager(plain)
    assert not gm_plain.is_git_repo()
    assert gm_plain.init_git_repo() is True
    assert (plain / ".gitignore").exists()
    assert gm_plain.is_git_repo()

    (git_repo / ".worktreeinclude").write_text(".env.local\n", encoding="utf-8")
    (git_repo / ".env.local").write_text("DEMO_FLAG=1\n", encoding="utf-8")
    gm = GitWorktreeManager(git_repo)
    info = gm.create_worktree("task-42")
    wt = Path(str(info["worktree_path"]))
    try:
        assert wt.exists()
        assert info["branch"] == "autopilot/task-42"
        assert (wt / ".env.local").read_text(encoding="utf-8") == "DEMO_FLAG=1\n"
        assert int(info["port"]) > 0

        # Direct checkpoint on main must be refused.
        (git_repo / "main_edit.txt").write_text("hi\n", encoding="utf-8")
        with pytest.raises(RuntimeError, match="protected branch"):
            gm.create_wip_checkpoint("task-42", cwd=git_repo)

        # Checkpoint inside worktree branch succeeds.
        (wt / "feature.py").write_text("VALUE = 7\n", encoding="utf-8")
        sha = gm.create_wip_checkpoint("task-42", cwd=wt)
        assert sha and len(sha) >= 7
    finally:
        gm.remove_worktree(wt, force=True)


def test_file_claim_registry_blocks_conflicts_and_releases(autopilot_env, git_repo: Path) -> None:
    _, _, db = autopilot_env
    claimed, conflicts = db.claim_files(str(git_repo), "task-1", ["app.py", "src/x.py"], task_id="task-1")
    assert claimed == ["app.py", "src/x.py"]
    assert conflicts == []

    claimed2, conflicts2 = db.claim_files(str(git_repo), "task-2", ["app.py", "other.py"], task_id="task-2")
    assert claimed2 == ["other.py"]
    assert len(conflicts2) == 1 and conflicts2[0]["file_path"] == "app.py"
    assert db.find_file_conflict(str(git_repo), str(git_repo / "app.py"), "task-2") is not None
    assert db.find_file_conflict(str(git_repo), str(git_repo / "app.py"), "task-1") is None

    released = db.release_claims(str(git_repo), task_id="task-1")
    assert released == 2
    assert db.find_file_conflict(str(git_repo), "app.py", "task-2") is None
