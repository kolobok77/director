"""Self-contained zero-network HTML dashboard generator for Project Autopilot."""

from __future__ import annotations

import html
import json
from pathlib import Path

from .db import AutopilotDB
from .models import utc_now
from .profile_store import ProfileStore


def _esc(val: object) -> str:
    return html.escape(str(val if val is not None else ""), quote=True)


def generate_dashboard_html(
    workspace_path: str | Path,
    db: AutopilotDB,
    profile_store: ProfileStore,
) -> str:
    """Render a self-contained HTML dashboard with zero external network assets."""
    ws = str(Path(workspace_path).resolve())
    project = db.get_project(ws)
    tasks = db.list_tasks(ws)
    claims = db.list_file_claims(ws)
    lessons = profile_store.load_lessons(active_only=False)
    reviews = profile_store.load_review_events(limit=100)
    traces = profile_store.load_traces(limit=120)
    grad = profile_store.load_graduation()
    savings = db.token_savings_summary(ws)
    docs = profile_store.read_profile_docs()
    now = utc_now()

    counts = db.task_status_counts(ws)
    proposed = sum(1 for r in reviews if r.event == "review")
    delivered = sum(1 for r in reviews if r.event == "outcome" and r.delivery_status == "delivered")
    confirmed = sum(1 for r in reviews if r.confirmed_resumed)
    overridden = sum(1 for r in reviews if r.event == "override")

    task_rows = "".join(
        f"<tr><td><code>{_esc(t.id)}</code></td>"
        f"<td>{_esc(t.title)}</td>"
        f"<td><span class='badge st-{_esc(t.status)}'>{_esc(t.status)}</span></td>"
        f"<td>{_esc(t.phase)}</td>"
        f"<td>{'📌' if t.pinned else ''}</td>"
        f"<td><code>{_esc(t.git_branch or '-')}</code></td>"
        f"<td>{t.retry_count}/{t.max_retries}</td>"
        f"<td>{_esc(t.stop_reason or '-')}</td></tr>"
        for t in tasks
    ) or "<tr><td colspan='8' class='muted'>No tasks registered yet.</td></tr>"

    claim_rows = "".join(
        f"<tr><td><code>{_esc(c.file_path)}</code></td><td>{_esc(c.owner_id)}</td><td>{_esc(c.task_id or '-')}</td></tr>"
        for c in claims
    ) or "<tr><td colspan='3' class='muted'>No active file claims.</td></tr>"

    review_rows = "".join(
        f"<tr><td>#{r.run}</td><td>{_esc(r.event)}</td><td><code>{_esc(r.task_id or '-')}</code></td>"
        f"<td>{_esc(r.verdict or r.decision or '-')}</td>"
        f"<td>{_esc(r.reason or r.operator_words or '')}</td>"
        f"<td>{_esc(r.ts.strftime('%Y-%m-%d %H:%M'))}</td></tr>"
        for r in reversed(reviews)
    ) or "<tr><td colspan='6' class='muted'>No audit log entries yet.</td></tr>"

    lesson_rows = "".join(
        f"<tr><td><code>{_esc(l.id)}</code></td>"
        f"<td>{_esc(l.kind)}</td><td>{_esc(l.scope)}</td>"
        f"<td>{_esc('active' if l.is_active(now) else ('ended' if l.ended_at else ('disabled' if l.disabled else 'expired')))}</td>"
        f"<td>{_esc(l.operator_words)}</td>"
        f"<td>{_esc(l.interpretation)}</td>"
        f"<td>{_esc(l.applies_when)}</td></tr>"
        for l in lessons
    ) or "<tr><td colspan='7' class='muted'>No scoped lessons recorded yet.</td></tr>"

    trace_rows = "".join(
        f"<tr><td>{_esc(tr.ts.strftime('%H:%M:%S'))}</td><td>{_esc(tr.event_type)}</td>"
        f"<td><code>{_esc(tr.tool_name or '-')}</code></td><td>{_esc(tr.task_id or '-')}</td>"
        f"<td>{tr.tokens_saved_est}</td><td>{_esc(tr.error or '')}</td></tr>"
        for tr in reversed(traces)
    ) or "<tr><td colspan='6' class='muted'>No trace events yet.</td></tr>"

    profile_cards = "".join(
        f"<div class='card'><h4>{_esc(name)}</h4><pre>{_esc(text)}</pre></div>"
        for name, text in docs.items()
    )

    payload_json = json.dumps(
        {
            "workspace": ws,
            "mode": project.mode if project else "learning",
            "stack": project.tech_stack if project else [],
            "counts": counts,
            "savings": savings,
        },
        ensure_ascii=False,
    ).replace("</", "<\\/")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Project Autopilot — {_esc(Path(ws).name)}</title>
<style>
  :root {{
    --bg: #0f172a; --panel: #1e293b; --line: #334155;
    --text: #e2e8f0; --muted: #94a3b8; --accent: #38bdf8;
    --ok: #22c55e; --warn: #f59e0b; --err: #ef4444;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); padding: 20px; }}
  header {{ display: flex; justify-content: space-between; align-items: baseline; border-bottom: 1px solid var(--line); padding-bottom: 12px; margin-bottom: 16px; }}
  h1 {{ margin: 0; font-size: 20px; }}
  .sub {{ color: var(--muted); font-size: 13px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px; margin-bottom: 16px; }}
  .kpi {{ background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 12px; }}
  .kpi .val {{ font-size: 22px; font-weight: 700; color: var(--accent); }}
  .kpi .lbl {{ font-size: 12px; color: var(--muted); }}
  nav {{ display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 16px; }}
  button.tab {{ background: var(--panel); color: var(--text); border: 1px solid var(--line); padding: 8px 14px; border-radius: 8px; cursor: pointer; font-weight: 600; }}
  button.tab.active {{ background: var(--accent); color: #0f172a; border-color: var(--accent); }}
  section.pane {{ display: none; }}
  section.pane.active {{ display: block; }}
  .card {{ background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 14px; margin-bottom: 14px; overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--line); vertical-align: top; }}
  th {{ color: var(--muted); font-weight: 600; }}
  code {{ background: rgba(148,163,184,0.16); padding: 1px 5px; border-radius: 4px; font-size: 12px; }}
  pre {{ white-space: pre-wrap; margin: 0; font-size: 12px; color: var(--text); }}
  .muted {{ color: var(--muted); }}
  .badge {{ padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; border: 1px solid var(--line); }}
  .st-completed {{ color: var(--ok); border-color: var(--ok); }}
  .st-stopped, .st-needs_human {{ color: var(--warn); border-color: var(--warn); }}
  .st-paused_by_user {{ color: var(--muted); }}
  .st-running {{ color: var(--accent); border-color: var(--accent); }}
  .grid-2 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; }}
</style>
</head>
<body>
<header>
  <div>
    <h1>Project Autopilot — {_esc(Path(ws).name)}</h1>
    <div class="sub">{_esc(ws)} · Mode: <strong>{_esc(project.mode if project else 'learning')}</strong> · Graduation: {grad.reviewed}/{grad.goal}</div>
  </div>
  <div class="sub">Generated {_esc(now.strftime('%Y-%m-%d %H:%M UTC'))} · offline / zero-network</div>
</header>

<div class="kpis">
  <div class="kpi"><div class="val">{len(tasks)}</div><div class="lbl">Total Tasks</div></div>
  <div class="kpi"><div class="val">{counts.get('stopped', 0)}</div><div class="lbl">Stopped</div></div>
  <div class="kpi"><div class="val">{counts.get('completed', 0)}</div><div class="lbl">Completed</div></div>
  <div class="kpi"><div class="val">{len([l for l in lessons if l.is_active(now)])}</div><div class="lbl">Active Lessons</div></div>
  <div class="kpi"><div class="val">{savings['estimated_tokens_saved']}</div><div class="lbl">Est. Tokens Saved</div></div>
  <div class="kpi"><div class="val">{proposed}/{delivered}/{confirmed}/{overridden}</div><div class="lbl">Prop/Deliv/Conf/Over</div></div>
</div>

<nav>
  <button class="tab active" onclick="openTab('logs', this)">Audit Logs &amp; Verdicts</button>
  <button class="tab" onclick="openTab('tasks', this)">Focus / DAG / Worktrees</button>
  <button class="tab" onclick="openTab('memory', this)">Scoped Learnings &amp; Profile</button>
  <button class="tab" onclick="openTab('traces', this)">Traces &amp; Token Savings</button>
</nav>

<section id="pane-logs" class="pane active">
  <div class="card">
    <h3>Audit Log</h3>
    <table><thead><tr><th>Run</th><th>Event</th><th>Task</th><th>Verdict</th><th>Details</th><th>Time</th></tr></thead>
    <tbody>{review_rows}</tbody></table>
  </div>
</section>

<section id="pane-tasks" class="pane">
  <div class="card">
    <h3>Task DAG &amp; Worktrees</h3>
    <table><thead><tr><th>ID</th><th>Title</th><th>Status</th><th>Phase</th><th>Pin</th><th>Branch</th><th>Retries</th><th>Stop Reason</th></tr></thead>
    <tbody>{task_rows}</tbody></table>
  </div>
  <div class="card">
    <h3>Active File Claims</h3>
    <table><thead><tr><th>File</th><th>Owner</th><th>Task</th></tr></thead>
    <tbody>{claim_rows}</tbody></table>
  </div>
</section>

<section id="pane-memory" class="pane">
  <div class="card">
    <h3>Scoped Lessons (Verbatim vs Interpretation)</h3>
    <table><thead><tr><th>ID</th><th>Kind</th><th>Scope</th><th>Status</th><th>Operator Words</th><th>Interpretation</th><th>Applies When</th></tr></thead>
    <tbody>{lesson_rows}</tbody></table>
  </div>
  <div class="grid-2">{profile_cards}</div>
</section>

<section id="pane-traces" class="pane">
  <div class="card">
    <h3>Compression &amp; Telemetry Summary</h3>
    <p>Events: <strong>{savings['events']}</strong> · Raw chars: <strong>{savings['raw_chars']}</strong> · Compressed chars: <strong>{savings['compressed_chars']}</strong> · Saved chars: <strong>{savings['saved_chars']}</strong> · Est. tokens saved: <strong>{savings['estimated_tokens_saved']}</strong></p>
  </div>
  <div class="card">
    <h3>Recent Traces</h3>
    <table><thead><tr><th>Time</th><th>Type</th><th>Tool</th><th>Task</th><th>Tokens Saved</th><th>Error</th></tr></thead>
    <tbody>{trace_rows}</tbody></table>
  </div>
</section>

<script id="autopilot-state" type="application/json">{payload_json}</script>
<script>
function openTab(id, btn) {{
  document.querySelectorAll('.pane').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('button.tab').forEach(b => b.classList.remove('active'));
  document.getElementById('pane-' + id).classList.add('active');
  btn.classList.add('active');
}}
</script>
</body>
</html>
"""


def export_dashboard(
    workspace_path: str | Path,
    db: AutopilotDB,
    profile_store: ProfileStore,
    output_path: str | Path | None = None,
) -> Path:
    html_text = generate_dashboard_html(workspace_path, db, profile_store)
    if output_path is not None:
        dest = Path(output_path).resolve()
    else:
        stamp = utc_now().strftime("%Y%m%d-%H%M%S")
        dest = profile_store.config.dashboard_dir / f"dashboard-{Path(workspace_path).name}-{stamp}.html"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(html_text, encoding="utf-8")
    return dest
