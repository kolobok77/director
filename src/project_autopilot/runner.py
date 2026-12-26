"""TaskRunner adapters for Desktop Antigravity App (agentapi), VPS/Server (agy CLI & optional SDK), and noop."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from typing import Protocol

from .config import AutopilotConfig
from .models import RunDispatchResult, TaskRecord


class TaskRunner(Protocol):
    name: str

    def dispatch(self, task: TaskRecord, prompt: str, *, new_conversation: bool = False) -> RunDispatchResult:
        ...


class AgentAPIRunner:
    """Desktop Antigravity App adapter using built-in sidecar `agentapi` CLI (no API key needed)."""

    name = "agentapi"

    def __init__(self, executable: str = "agentapi") -> None:
        self.executable = executable

    def dispatch(self, task: TaskRecord, prompt: str, *, new_conversation: bool = False) -> RunDispatchResult:
        if task.conversation_id and not new_conversation:
            cmd = [self.executable, "send-message", task.conversation_id, prompt]
            action = "send-message"
        else:
            cmd = [self.executable, "new-conversation", prompt]
            action = "new-conversation"
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
            if proc.returncode != 0:
                return RunDispatchResult(
                    ok=False,
                    runner=self.name,
                    action=action,
                    conversation_id=task.conversation_id,
                    command=cmd,
                    error=proc.stderr.strip() or f"exit {proc.returncode}",
                )
            return RunDispatchResult(
                ok=True,
                runner=self.name,
                action=action,
                conversation_id=task.conversation_id,
                message=proc.stdout.strip(),
                command=cmd,
            )
        except OSError as exc:
            return RunDispatchResult(
                ok=False,
                runner=self.name,
                action=action,
                conversation_id=task.conversation_id,
                command=cmd,
                error=str(exc),
            )


class AgyCLIRunner:
    """VPS / Linux Server headless adapter using `agy -p`."""

    name = "agy_cli"

    def __init__(self, executable: str = "agy") -> None:
        self.executable = executable

    def dispatch(self, task: TaskRecord, prompt: str, *, new_conversation: bool = False) -> RunDispatchResult:
        cmd = [self.executable, "-p", prompt]
        if task.conversation_id and not new_conversation:
            cmd.extend(["--resume", task.conversation_id])
        action = "headless-resume" if (task.conversation_id and not new_conversation) else "headless-new"
        cwd = task.worktree_path or task.workspace_path
        try:
            proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=600, check=False)
            if proc.returncode != 0:
                return RunDispatchResult(
                    ok=False,
                    runner=self.name,
                    action=action,
                    conversation_id=task.conversation_id,
                    command=cmd,
                    error=proc.stderr.strip() or f"exit {proc.returncode}",
                )
            return RunDispatchResult(
                ok=True,
                runner=self.name,
                action=action,
                conversation_id=task.conversation_id,
                message=proc.stdout.strip()[:2000],
                command=cmd,
            )
        except OSError as exc:
            return RunDispatchResult(
                ok=False,
                runner=self.name,
                action=action,
                conversation_id=task.conversation_id,
                command=cmd,
                error=str(exc),
            )


class SDKRunner:
    """Optional VPS/CI adapter backed by `google-antigravity` Python SDK (lazy import)."""

    name = "sdk"

    def __init__(self, save_dir: str) -> None:
        self.save_dir = save_dir

    def dispatch(self, task: TaskRecord, prompt: str, *, new_conversation: bool = False) -> RunDispatchResult:
        try:
            from google.antigravity import Agent, CapabilitiesConfig, LocalAgentConfig  # type: ignore[import-not-found]
        except ImportError:
            return RunDispatchResult(
                ok=False,
                runner=self.name,
                action="sdk-run",
                conversation_id=task.conversation_id,
                error="Optional extra `google-antigravity` is not installed. Install with: pip install 'project-autopilot[sdk]'",
            )

        async def _run() -> tuple[str | None, str]:
            cfg = LocalAgentConfig(
                conversation_id=None if new_conversation else task.conversation_id,
                save_dir=self.save_dir,
                capabilities=CapabilitiesConfig(),
            )
            async with Agent(cfg) as agent:
                response = await agent.chat(prompt)
                text = await response.text()
                return getattr(agent, "conversation_id", task.conversation_id), text

        try:
            conv_id, text = asyncio.run(_run())
            return RunDispatchResult(
                ok=True,
                runner=self.name,
                action="sdk-resume" if (task.conversation_id and not new_conversation) else "sdk-new",
                conversation_id=conv_id,
                message=text[:2000],
            )
        except Exception as exc:
            return RunDispatchResult(
                ok=False,
                runner=self.name,
                action="sdk-run",
                conversation_id=task.conversation_id,
                error=str(exc),
            )


class NoopRunner:
    """Dry-run / fallback runner used when no live dispatcher is present."""

    name = "noop"

    def dispatch(self, task: TaskRecord, prompt: str, *, new_conversation: bool = False) -> RunDispatchResult:
        return RunDispatchResult(
            ok=True,
            runner=self.name,
            action="dry-run",
            conversation_id=task.conversation_id,
            message=f"[noop] Prepared prompt ({len(prompt)} chars) for task {task.id}",
        )


def resolve_runner(config: AutopilotConfig) -> TaskRunner:
    """Select the appropriate TaskRunner adapter for the current host environment."""
    if config.runner_mode == "agentapi":
        return AgentAPIRunner()
    if config.runner_mode == "agy_cli":
        return AgyCLIRunner()
    if config.runner_mode == "sdk":
        return SDKRunner(str(config.state_dir / "sdk_sessions"))
    if config.runner_mode == "noop":
        return NoopRunner()

    # Auto-detection: Desktop App sidecar -> VPS agy CLI -> optional SDK -> noop.
    if shutil.which("agentapi"):
        return AgentAPIRunner()
    if shutil.which("agy"):
        return AgyCLIRunner()
    if config.v2_modules.sdk_runner and os.environ.get("GEMINI_API_KEY"):
        return SDKRunner(str(config.state_dir / "sdk_sessions"))
    return NoopRunner()
