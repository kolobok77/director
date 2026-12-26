---
name: autopilot-init
description: >-
  Onboard any repository into Director (Project Autopilot): detect stack and
  verification commands, initialize Git if needed, create Director-style profile
  templates, mine Git history, and export learned rules to .agents/rules/.
---

# Autopilot Init

Use this skill when connecting a project to Director for the first time.

## Tooling Mode (MCP or CLI Fallback)

- **If `autopilot_*` MCP tools are available**, call them directly.
- **If running in Remote Agents without an MCP server**, use the CLI fallback:
  ```bash
  [ -d /tmp/director ] || git clone --depth=1 https://github.com/kolobok77/director /tmp/director
  alias director-cli='PYTHONPATH=/tmp/director/src python3 -m project_autopilot.cli'
  ```

## Steps

1. Initialize the workspace profile and mine Git history:
   - MCP: `autopilot_init_project(workspace_path=".", mode="learning", init_git=false)`
   - CLI fallback:
     ```bash
     PYTHONPATH=/tmp/director/src python3 -m project_autopilot.cli init . --mode learning
     ```
2. Review the detected stack, `test_command`, `lint_command`, `build_command`, and any starter lessons mined from Git history.
3. Inspect status (`autopilot_status` or `python3 -m project_autopilot.cli status .`) to confirm `what.md`, `how.md`, `limits.md`, `qa.md`, and `.agents/rules/autopilot-learned.md` exist.
4. For **Remote Agents**, export rules, stdlib hooks, skills, and subagents into `.agents/`:
   - MCP: `autopilot_sync_workspace(workspace_path=".")`
   - CLI fallback:
     ```bash
     PYTHONPATH=/tmp/director/src python3 -m project_autopilot.cli sync-workspace .
     ```
5. Present a short summary showing the detected stack, active mode, and suggested next command (`/autopilot-scan` or `/autopilot-run`).
