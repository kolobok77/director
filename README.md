# Director (Antigravity Plugin)

Native Antigravity plugin (`director`) for autonomous project stewardship, Director-style continuous learning, token optimization, parallel `git worktree` execution, and stopped-task recovery across **Desktop Antigravity App**, **VPS / Linux Server**, and **Antigravity Remote Agents** (including tablet/web workflows).

## What It Includes

- **Director Practices**: Zero-Token Focus Gate (`quiet_seconds`, `fullyIdle`, 48h/7d rotation, `pinned`, `priorities.json`), progressive `learning` → `auto` graduation (milestones at 10 / 20 / 30 reviews), Scoped Correction Memory separating verbatim `operator_words` from `interpretation` across dual `profile/lessons.jsonl` & `state/lessons.jsonl` journals, 4-file operator profile (`what.md`, `how.md`, `limits.md`, `qa.md`), Phase & Authorization Gate, Pre-Delivery Recheck, and prompt-injection-safe Habit Scanner.
- **v1 Token, Parallelism & Safety Guards**: `PostToolUse` Output Compressor (`overwriteResult`), Secret & Destructive Guard, Junk-Read Guard, Doom-Loop Detector, Silent Failure / Anti-Cheating Guard, Blast-Radius Guard, `git worktree` pool with `.worktreeinclude` + WIP checkpoints, SQLite `file_claims` registry, SQLite FTS5 search, `.agents/rules/autopilot-learned.md` exporter (`<= 24,000` bytes), and a zero-network HTML dashboard.
- **3-Environment Adapters**:
  1. **Desktop Antigravity App** (zero API keys): `AgentAPIRunner` + local `stdio` MCP + `sidecars/watchdog/sidecar.json`
  2. **VPS / Linux Server**: `AgyCLIRunner` (`agy -p`) + optional `SDKRunner` (`pip install -e ".[sdk]"`) + Streamable HTTP MCP server (`mcp>=2.0` with Bearer auth & `TransportSecuritySettings`) + `systemd` unit export
  3. **Antigravity Remote Agents (Tablet / Web)**: `director sync-workspace` (exports `.agents/rules/`, self-contained stdlib `.agents/hooks.json` + hook script, `.agents/skills/`, and `.agents/agents/`) + `/schedule` + optional `director export-remote-mcp`

## Quick Setup for Remote Agents (Tablet / Cloud)

In any project chat on Remote Agents, ask your agent to pull Director's workspace assets from `kolobok77/director`, or run:

```bash
git clone --depth=1 https://github.com/kolobok77/director /tmp/director
PYTHONPATH=/tmp/director/src python3 -m project_autopilot.cli sync-workspace .
```

Then commit and push `.agents/` to your project's repository. Every new Remote session in that project will automatically load the rules, stdlib hooks, skills, and subagents. Pair with `/schedule` for cloud task recovery.

## Install Locally (Desktop App & CLI)

```bash
uv venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/director validate .
agy plugin validate --strict .
agy plugin install .
```

In Antigravity App: open **Plugins → Installed → Director → Enable**, select your workspace directory in **Review Permissions**, keep **Orchestrator** selected, and run `/autopilot-init`.

## VPS / Server Deployment

```bash
# Run Streamable HTTP MCP server with Bearer auth
director serve-mcp --transport streamable-http --host 0.0.0.0 --port 8765 \
  --bearer-token "$AUTOPILOT_MCP_TOKEN" \
  --allowed-host mcp.example.com --allowed-origin https://antigravity.google.com

# Generate systemd service units for daemon + remote MCP server
director export-systemd --workspace /srv/my-repo --output ./deploy/systemd

# Generate Remote Agents Streamable HTTP mcp_config.json snippet
director export-remote-mcp --url https://mcp.example.com/mcp
```

## Verification

```bash
.venv/bin/pytest -v
.venv/bin/director validate .
```
