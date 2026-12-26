---
name: autopilot-run
description: >-
  Run, pause, or review Director queues: switch between learning and auto modes,
  step stopped-task recovery, delegate a single task immediately, manage isolated
  git worktrees, and configure Remote Agents /schedule triggers.
---

# Autopilot Run

Use this skill to control autonomous execution and stopped-task recovery.

## Tooling Mode (MCP or CLI Fallback)

- **If `autopilot_*` MCP tools are available**, call them directly.
- **If running in Remote Agents without an MCP server**, bootstrap `/tmp/director` if absent (`git clone --depth=1 https://github.com/kolobok77/director /tmp/director`) and use `PYTHONPATH=/tmp/director/src python3 -m project_autopilot.cli`.

## Desktop App, VPS & Remote CLI

1. Inspect queue status:
   - MCP: `autopilot_status(workspace_path=".")`
   - CLI fallback: `PYTHONPATH=/tmp/director/src python3 -m project_autopilot.cli status .`
2. Run one Zero-Token Focus Gate sweep:
   - MCP: `autopilot_step_queue(workspace_path=".", max_tasks=1)`
   - CLI fallback: `PYTHONPATH=/tmp/director/src python3 -m project_autopilot.cli daemon --workspace . --once`
3. In `learning` mode, show the proposed verdict and action from `state/log.jsonl` and record the operator's answer (`approve` | `correct` | `skip`) via `autopilot_review_decision` or CLI `review <run_number> <decision>`.
4. To execute a specific task immediately even in `learning` mode, call `autopilot_delegate(task_id)` or CLI `delegate <task_id>`.
5. To switch modes explicitly, call `autopilot_set_mode(workspace_path=".", mode="learning"|"auto")` or CLI `mode <learning|auto> --workspace .`.
6. For parallel tasks, create isolated worktrees via `autopilot_create_worktree` (or CLI `worktree create <task_id> --workspace .`) and claim target files via `autopilot_claim_files`.

## Remote Agents Cloud Watchdog (`/schedule`)

When running in **Antigravity Remote Agents** (where desktop `sidecars` do not run):
1. Ensure `.agents/` is committed (`PYTHONPATH=/tmp/director/src python3 -m project_autopilot.cli sync-workspace .`).
2. Set up a native cloud trigger with `/schedule` (e.g., every 30 minutes) using the prompt:
   > Check for stopped or ready tasks in Director (via Remote HTTP MCP `autopilot_status` / `autopilot_step_queue` or the CLI fallback in `/tmp/director`). Respect `paused_by_user`, phase limits, quiet windows, and verification commands. Escalate genuine blockers to the user.
