---
name: autopilot-dashboard
description: >-
  Generate a self-contained zero-network HTML dashboard displaying audit logs,
  task DAG and worktrees, scoped learnings and operator profile, execution traces,
  and estimated token savings from output compression and the Zero-Token Gate.
---

# Autopilot Dashboard

Use this skill when the user wants a visual overview of Project Autopilot state, logs, memory, or token savings.

## Steps

1. Call `autopilot_export_dashboard(workspace_path)` (or run `autopilot dashboard <workspace>`).
2. Confirm the returned `.html` file path exists and contains no external network dependencies.
3. Share the clickable `file://` link (or embed it as an artifact when running inside Antigravity App).
