---
name: autopilot-dashboard
description: >-
  Generate a self-contained zero-network HTML dashboard displaying audit logs,
  task DAG and worktrees, scoped learnings and operator profile, execution traces,
  and estimated token savings from output compression and the Zero-Token Gate.
---

# Autopilot Dashboard

Use this skill when the user wants a visual overview of Director state, logs, memory, or token savings.

## Steps

1. Export the zero-network HTML dashboard:
   - MCP: `autopilot_export_dashboard(workspace_path=".")`
   - CLI fallback (Remote Agents without MCP):
     ```bash
     [ -d /tmp/director ] || git clone --depth=1 https://github.com/kolobok77/director /tmp/director
     PYTHONPATH=/tmp/director/src python3 -m project_autopilot.cli dashboard .
     ```
2. Confirm the returned `.html` file path exists and contains no external network dependencies.
3. Share the clickable `file://` link (or copy into the conversation artifact directory to embed/view inline).
