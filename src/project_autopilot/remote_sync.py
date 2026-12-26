"""Remote Agents workspace sync, systemd unit generator, and remote MCP config exporter."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from .config import AutopilotConfig
from .db import AutopilotDB
from .learning import sync_learned_rules
from .profile_store import ProfileStore

_REMOTE_HOOK_SCRIPT = '''#!/usr/bin/env python3
"""Self-contained stdlib-only Project Autopilot hook for Antigravity Remote Agents."""

from __future__ import annotations

import json
import re
import sys

SECRET_PATTERNS = (
    re.compile(r"\\bAKIA[0-9A-Z]{16}\\b"),
    re.compile(r"\\bgh[pousr]_[A-Za-z0-9]{20,}\\b"),
    re.compile(r"\\bAIza[0-9A-Za-z\\-_]{25,}\\b"),
    re.compile(r"\\bsk-[A-Za-z0-9\\-_]{20,}\\b"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
)
DESTRUCTIVE_PATTERNS = (
    re.compile(r"(?i)\\brm\\s+-[a-z]*r[a-z]*f[a-z]*\\s+(?:/|~|\\$HOME|\\*|\\.\\.)(?:\\s|$|/)"),
    re.compile(r"(?i)\\bgit\\s+push\\b.*(?:--force\\b|-f\\b|--force-with-lease\\b)"),
    re.compile(r"(?i)\\bDROP\\s+(?:TABLE|DATABASE|SCHEMA)\\b"),
)
LOCKFILES = {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock", "uv.lock", "Cargo.lock"}


def handle_pre_tool(payload: dict) -> dict:
    tc = payload.get("toolCall") or {}
    name = str(tc.get("name") or "")
    args = tc.get("args") or {}
    if name == "run_command":
        cmd = str(args.get("CommandLine") or args.get("command") or "")
        for pat in DESTRUCTIVE_PATTERNS:
            if pat.search(cmd):
                return {"decision": "deny", "reason": "Blocked destructive command by Project Autopilot remote hook."}
        for pat in SECRET_PATTERNS:
            if pat.search(cmd):
                return {"decision": "deny", "reason": "Blocked potential secret in command by Project Autopilot remote hook."}
    elif name == "view_file":
        path = str(args.get("AbsolutePath") or args.get("path") or "")
        if any(path.endswith("/" + lf) or path == lf for lf in LOCKFILES):
            return {"decision": "deny", "reason": "Skipped lockfile read to save context tokens."}
    else:
        combined = "\\n".join(str(args.get(k, "")) for k in ("CodeContent", "ReplacementContent", "content", "new_str"))
        for pat in SECRET_PATTERNS:
            if pat.search(combined):
                return {"decision": "deny", "reason": "Blocked potential hardcoded secret in file write."}
    return {"decision": "allow"}


def handle_post_tool(payload: dict) -> dict:
    result = payload.get("result")
    if isinstance(result, str):
        lines = result.splitlines()
        if len(lines) > 80:
            head = lines[:10]
            tail = lines[-20:]
            key = [l[:220] for l in lines[10:-20] if re.search(r"(?i)(error|failed|traceback|assert|passed|warning)", l)][:40]
            compact = ["[autopilot-remote compressed " + str(len(lines)) + " lines]", *head, *key, "...", *tail]
            return {"overwriteResult": "\\n".join(compact)}
    return {}


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            sys.stdout.write("{}")
            return 0
        payload = json.loads(raw)
        event = payload.get("hookEventName")
        if event == "PreToolUse":
            out = handle_pre_tool(payload)
        elif event == "PostToolUse":
            out = handle_post_tool(payload)
        elif event == "Stop" and payload.get("terminationReason") == "NO_TOOL_CALL" and not payload.get("continuationActive"):
            out = {}
        else:
            out = {}
        sys.stdout.write(json.dumps(out))
    except Exception:
        sys.stdout.write("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def sync_workspace_for_remote(
    workspace_path: str | Path,
    config: AutopilotConfig,
    profile_store: ProfileStore,
    db: AutopilotDB,
    *,
    copy_skills: bool = True,
    copy_agents: bool = True,
) -> dict[str, object]:
    """Export rules, stdlib-only .agents/hooks.json, skills, and agents into a repo for Remote Agents."""
    ws = Path(workspace_path).resolve()
    rules_info = sync_learned_rules(ws, profile_store, db, max_bytes=config.guardrails.max_rules_bytes)

    scripts_dir = ws / ".agents" / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    hook_script = scripts_dir / "autopilot_remote_hook.py"
    hook_script.write_text(_REMOTE_HOOK_SCRIPT, encoding="utf-8")
    hook_script.chmod(0o755)

    remote_hooks = {
        "director-remote": {
            "enabled": True,
            "PreToolUse": [
                {
                    "matcher": "run_command|write_to_file|replace_file_content|edit_file|view_file",
                    "hooks": [{"type": "command", "command": "python3 ./scripts/autopilot_remote_hook.py", "timeout": 10}],
                }
            ],
            "PostToolUse": [
                {
                    "matcher": "run_command",
                    "hooks": [{"type": "command", "command": "python3 ./scripts/autopilot_remote_hook.py", "timeout": 10}],
                }
            ],
            "Stop": [{"type": "command", "command": "python3 ./scripts/autopilot_remote_hook.py", "timeout": 10}],
        }
    }
    hooks_file = ws / ".agents" / "hooks.json"
    hooks_file.write_text(json.dumps(remote_hooks, indent=2) + "\n", encoding="utf-8")

    copied_skills: list[str] = []
    if copy_skills and (config.plugin_root / "skills").exists():
        dst_skills = ws / ".agents" / "skills"
        dst_skills.mkdir(parents=True, exist_ok=True)
        for skill_dir in sorted((config.plugin_root / "skills").iterdir()):
            if not skill_dir.is_dir():
                continue
            target = dst_skills / skill_dir.name
            shutil.copytree(skill_dir, target, dirs_exist_ok=True)
            copied_skills.append(skill_dir.name)

    copied_agents: list[str] = []
    if copy_agents and (config.plugin_root / "agents").exists():
        dst_agents = ws / ".agents" / "agents"
        dst_agents.mkdir(parents=True, exist_ok=True)
        for agent_file in sorted((config.plugin_root / "agents").glob("*.md")):
            shutil.copy2(agent_file, dst_agents / agent_file.name)
            copied_agents.append(agent_file.name)

    director_rule_path: str | None = None
    base_rule_src = config.plugin_root / "rules" / "AGENTS.md"
    if base_rule_src.exists():
        dst_rule = ws / ".agents" / "rules" / "director.md"
        dst_rule.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(base_rule_src, dst_rule)
        director_rule_path = str(dst_rule)

    return {
        "workspace_path": str(ws),
        "rules": rules_info,
        "director_rule_path": director_rule_path,
        "hooks_file": str(hooks_file),
        "hook_script": str(hook_script),
        "skills_copied": copied_skills,
        "agents_copied": copied_agents,
    }


def generate_remote_mcp_config(
    url: str,
    token_var: str = "AUTOPILOT_MCP_TOKEN",
    server_name: str = "autopilot-remote",
) -> dict:
    """Generate a Remote Agents / Antigravity Streamable HTTP mcp_config.json snippet."""
    return {
        "mcpServers": {
            server_name: {
                "url": url,
                "headers": {"Authorization": f"Bearer ${{{token_var}}}"},
                "variables": [
                    {
                        "name": token_var,
                        "title": "Project Autopilot MCP Token",
                        "description": "Bearer token for your VPS-hosted Project Autopilot Streamable HTTP MCP server.",
                    }
                ],
            }
        }
    }


def generate_systemd_units(
    *,
    workspace_path: str | Path,
    output_dir: str | Path,
    python_bin: str = "python3",
    data_dir: str | Path | None = None,
    port: int = 8765,
    host: str = "127.0.0.1",
) -> dict[str, str]:
    """Generate systemd unit files for VPS deployment (watchdog daemon + Streamable HTTP MCP)."""
    ws = str(Path(workspace_path).resolve())
    out = Path(output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    env_data = f"Environment=AUTOPILOT_DATA_DIR={Path(data_dir).resolve()}\n" if data_dir else ""

    daemon_unit = (
        "[Unit]\n"
        "Description=Project Autopilot Watchdog Daemon\n"
        "After=network.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"WorkingDirectory={ws}\n"
        f"{env_data}"
        f"ExecStart={python_bin} -m project_autopilot.cli daemon --workspace {ws} --interval 60\n"
        "Restart=always\n"
        "RestartSec=10\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )
    mcp_unit = (
        "[Unit]\n"
        "Description=Project Autopilot Streamable HTTP MCP Server\n"
        "After=network.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"WorkingDirectory={ws}\n"
        f"{env_data}"
        "EnvironmentFile=-%h/.config/project-autopilot/mcp.env\n"
        f"ExecStart={python_bin} -m project_autopilot.cli serve-mcp --transport streamable-http --host {host} --port {port}\n"
        "Restart=always\n"
        "RestartSec=5\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )
    daemon_path = out / "project-autopilot-daemon.service"
    mcp_path = out / "project-autopilot-mcp.service"
    daemon_path.write_text(daemon_unit, encoding="utf-8")
    mcp_path.write_text(mcp_unit, encoding="utf-8")
    return {
        "daemon_unit": str(daemon_path),
        "mcp_unit": str(mcp_path),
    }
