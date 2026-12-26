---
name: autopilot-run
description: >-
  Run, pause, or review Project Autopilot queues: switch between learning and
  auto modes, step stopped-task recovery, delegate a single task immediately,
  manage isolated git worktrees, and configure Remote Agents /schedule triggers.
---

# Autopilot Run

Use this skill to control autonomous execution and stopped-task recovery.

## Desktop App & VPS / Server

1. Call `autopilot_status(workspace_path)` to inspect `stopped`, `running`, `pending`, `needs_human`, and `paused_by_user` tasks plus the graduation progress (`reviewed / goal`).
2. To run one Zero-Token Focus Gate sweep, call `autopilot_step_queue(workspace_path, max_tasks=1)`.
3. In `learning` mode, show the proposed verdict and action from `state/log.jsonl` and call `autopilot_review_decision(run_id, decision="approve"|"correct"|"skip", ...)` after the operator replies.
4. To execute a specific task immediately even in `learning` mode, call `autopilot_delegate(workspace_path, task_id)`.
5. To switch modes explicitly, call `autopilot_set_mode(workspace_path, mode="learning"|"auto")`.
6. For parallel tasks, create isolated directories via `autopilot_create_worktree(workspace_path, task_id)` and claim target files via `autopilot_claim_files`.

## Remote Agents Cloud Watchdog (`/schedule`)

When running in **Antigravity Remote Agents** (where desktop `sidecars` do not run):
1. Ensure the repo has synced workspace assets (`autopilot sync-workspace .`).
2. Set up a native cloud trigger with `/schedule` (e.g., every 30 minutes, `resume_current_conversation: true`) using the prompt:
   > Check for stopped or ready tasks in Project Autopilot (via Remote HTTP MCP `autopilot_status` / `autopilot_step_queue` or local workspace state). Respect `paused_by_user`, phase limits, quiet windows, and verification commands. Escalate genuine blockers to the user.
