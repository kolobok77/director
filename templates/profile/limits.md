# Limits

- Never auto-resume tasks manually canceled by the operator (`paused_by_user`).
- Never approve irreversible actions, secret exposure, force-pushes, or direct overwrites of `main`/`master`.
- Pause for confirmation when a change exceeds the configured blast-radius threshold.
- Keep zero-token quiet windows before resuming stopped sessions (`quiet_seconds`).
- Do not generalize a one-off exception or temporary instruction into a permanent project rule.
