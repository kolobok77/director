"""Git bootstrap, isolated git worktree pool, .worktreeinclude copying, and WIP checkpoints."""

from __future__ import annotations

import shutil
import socket
import subprocess
from pathlib import Path

from .models import DiffStats

PROTECTED_BRANCHES = frozenset({"main", "master"})

DEFAULT_GITIGNORE = """# Project Autopilot / Python / Node defaults
__pycache__/
*.py[cod]
.venv/
node_modules/
dist/
build/
.env
.env.local
.DS_Store
.autopilot-worktrees/
"""


def _run_git(cwd: Path, args: list[str], check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=check,
        timeout=30,
    )


def allocate_free_port(preferred: int = 0) -> int:
    """Allocate an ephemeral local port for isolated worktree test servers."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", preferred))
        return int(sock.getsockname()[1])


class GitWorktreeManager:
    """Manages safe Git operations, parallel worktrees, and non-destructive checkpoints."""

    def __init__(self, workspace_path: str | Path) -> None:
        self.workspace_path = Path(workspace_path).resolve()
        self.worktrees_root = self.workspace_path.parent / f".{self.workspace_path.name}-autopilot-worktrees"

    def is_git_repo(self) -> bool:
        if not self.workspace_path.exists():
            return False
        res = _run_git(self.workspace_path, ["rev-parse", "--is-inside-work-tree"])
        return res.returncode == 0 and res.stdout.strip() == "true"

    def init_git_repo(self) -> bool:
        """Initialize Git repo with sensible .gitignore if not already initialized."""
        if self.is_git_repo():
            return False
        self.workspace_path.mkdir(parents=True, exist_ok=True)
        _run_git(self.workspace_path, ["init"], check=True)
        gitignore = self.workspace_path / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text(DEFAULT_GITIGNORE, encoding="utf-8")
        return True

    def current_branch(self, cwd: Path | None = None) -> str:
        target = cwd or self.workspace_path
        res = _run_git(target, ["rev-parse", "--abbrev-ref", "HEAD"])
        return res.stdout.strip() if res.returncode == 0 else ""

    def head_sha(self, cwd: Path | None = None) -> str | None:
        target = cwd or self.workspace_path
        res = _run_git(target, ["rev-parse", "HEAD"])
        return res.stdout.strip() if res.returncode == 0 else None

    def status_short(self, cwd: Path | None = None) -> str:
        target = cwd or self.workspace_path
        if not self.is_git_repo():
            return ""
        res = _run_git(target, ["status", "--short"])
        return res.stdout.strip() if res.returncode == 0 else ""

    def diff_stats(self, cwd: Path | None = None, base_ref: str | None = None) -> DiffStats:
        target = cwd or self.workspace_path
        if not self.is_git_repo():
            return DiffStats()
        args_stat = ["diff", "--numstat"]
        args_diff = ["diff"]
        if base_ref:
            args_stat.append(base_ref)
            args_diff.append(base_ref)
        numstat = _run_git(target, args_stat)
        diff = _run_git(target, args_diff)
        files: list[str] = []
        ins = 0
        dels = 0
        if numstat.returncode == 0:
            for line in numstat.stdout.splitlines():
                parts = line.split("\t")
                if len(parts) < 3:
                    continue
                add_s, del_s, fname = parts[0], parts[1], parts[2]
                if add_s.isdigit():
                    ins += int(add_s)
                if del_s.isdigit():
                    dels += int(del_s)
                files.append(fname)
        return DiffStats(
            files_changed=files,
            insertions=ins,
            deletions=dels,
            raw_diff=diff.stdout if diff.returncode == 0 else "",
        )

    def _copy_worktree_includes(self, worktree_dir: Path) -> list[str]:
        include_file = self.workspace_path / ".worktreeinclude"
        if not include_file.exists():
            return []
        copied: list[str] = []
        for raw in include_file.read_text(encoding="utf-8").splitlines():
            entry = raw.strip()
            if not entry or entry.startswith("#"):
                continue
            src = (self.workspace_path / entry).resolve()
            if not src.exists() or not src.is_relative_to(self.workspace_path):
                continue
            dst = worktree_dir / entry
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(src, dst)
            copied.append(entry)
        return copied

    def create_worktree(self, task_id: str, base_branch: str | None = None) -> dict[str, str | int | list[str]]:
        """Create an isolated git worktree on branch autopilot/<task_id> with .worktreeinclude & port."""
        if not self.is_git_repo():
            raise RuntimeError(f"{self.workspace_path} is not a Git repository")
        if self.head_sha() is None:
            raise RuntimeError("Repository has no commits yet; create an initial commit before adding worktrees")

        safe_id = task_id.replace("/", "-")
        branch = f"autopilot/{safe_id}"
        self.worktrees_root.mkdir(parents=True, exist_ok=True)
        worktree_dir = self.worktrees_root / safe_id
        if worktree_dir.exists():
            port = allocate_free_port()
            return {
                "worktree_path": str(worktree_dir),
                "branch": branch,
                "port": port,
                "copied_includes": [],
            }

        branch_exists = _run_git(self.workspace_path, ["show-ref", "--verify", f"refs/heads/{branch}"]).returncode == 0
        if branch_exists:
            res = _run_git(self.workspace_path, ["worktree", "add", str(worktree_dir), branch])
        else:
            cmd = ["worktree", "add", "-b", branch, str(worktree_dir)]
            if base_branch:
                cmd.append(base_branch)
            res = _run_git(self.workspace_path, cmd)
        if res.returncode != 0:
            raise RuntimeError(f"git worktree add failed: {res.stderr.strip()}")

        copied = self._copy_worktree_includes(worktree_dir)
        port = allocate_free_port()
        return {
            "worktree_path": str(worktree_dir),
            "branch": branch,
            "port": port,
            "copied_includes": copied,
        }

    def list_worktrees(self) -> list[dict[str, str]]:
        if not self.is_git_repo():
            return []
        res = _run_git(self.workspace_path, ["worktree", "list", "--porcelain"])
        if res.returncode != 0:
            return []
        items: list[dict[str, str]] = []
        current: dict[str, str] = {}
        for line in res.stdout.splitlines():
            if not line.strip():
                if current:
                    items.append(current)
                    current = {}
                continue
            key, _, val = line.partition(" ")
            current[key] = val
        if current:
            items.append(current)
        return items

    def remove_worktree(self, worktree_path: str | Path, force: bool = False) -> bool:
        target = Path(worktree_path).resolve()
        args = ["worktree", "remove"]
        if force:
            args.append("--force")
        args.append(str(target))
        res = _run_git(self.workspace_path, args)
        return res.returncode == 0

    def create_wip_checkpoint(
        self,
        task_id: str,
        *,
        cwd: Path | None = None,
        allow_main: bool = False,
    ) -> str | None:
        """Create a WIP commit checkpoint on a task branch; refuses direct commits to main/master."""
        target = Path(cwd).resolve() if cwd else self.workspace_path
        if not self.is_git_repo():
            return None
        branch = self.current_branch(target)
        if branch in PROTECTED_BRANCHES and not allow_main:
            raise RuntimeError(
                f"Refusing automatic WIP checkpoint directly on protected branch {branch!r}; use a task branch/worktree"
            )
        status = self.status_short(target)
        if not status:
            return self.head_sha(target)
        _run_git(target, ["add", "-A"], check=True)
        res = _run_git(
            target,
            ["commit", "-m", f"chore(autopilot): WIP checkpoint for {task_id}"],
        )
        if res.returncode != 0:
            raise RuntimeError(f"WIP commit failed: {res.stderr.strip()}")
        return self.head_sha(target)

    def recent_commits(self, limit: int = 30) -> list[dict[str, str]]:
        if not self.is_git_repo() or self.head_sha() is None:
            return []
        res = _run_git(
            self.workspace_path,
            ["log", f"-n{limit}", "--pretty=format:%H%x1f%s%x1f%an%x1f%aI"],
        )
        if res.returncode != 0:
            return []
        commits: list[dict[str, str]] = []
        for line in res.stdout.splitlines():
            parts = line.split("\x1f")
            if len(parts) == 4:
                commits.append({"sha": parts[0], "subject": parts[1], "author": parts[2], "date": parts[3]})
        return commits
