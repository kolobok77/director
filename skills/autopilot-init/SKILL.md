---
name: autopilot-init
description: >-
  Onboard any repository into Project Autopilot: detect stack and verification
  commands, initialize Git if needed, create Director-style profile templates,
  mine Git history, and export learned rules to .agents/rules/autopilot-learned.md.
---

# Autopilot Init

Use this skill when connecting a project to Project Autopilot for the first time.

## Steps

1. Call `autopilot_init_project` with the workspace root path (set `init_git=true` if the folder is not yet a Git repo, and choose initial `mode`: `"learning"` or `"auto"`).
2. Review the detected stack, `test_command`, `lint_command`, `build_command`, and any starter lessons mined from Git history.
3. Call `autopilot_status` to confirm the operator profile (`what.md`, `how.md`, `limits.md`, `qa.md`) and `.agents/rules/autopilot-learned.md` exist.
4. For **Remote Agents** (cloud sessions without local sidecars), run `autopilot sync-workspace <workspace>` to export `.agents/rules/`, self-contained stdlib `.agents/hooks.json`, and `.agents/skills/` into the repo.
5. Present a short summary showing the detected stack, active mode, and suggested next command (`/autopilot-scan` or `/autopilot-run`).
