"""Command-line interface for Project Autopilot across Desktop App, VPS/Server, and Remote Agents."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

from .config import AutopilotConfig
from .dashboard import export_dashboard
from .db import AutopilotDB
from .git_worktree import GitWorktreeManager
from .learning import learn_from_git_history, scan_recent_habits, scan_workspace, sync_learned_rules
from .models import ScopedLesson, TaskRecord
from .profile_store import ProfileStore
from .remote_sync import generate_remote_mcp_config, generate_systemd_units, sync_workspace_for_remote
from .watchdog import WatchdogEngine

_PLUGIN_NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_ALLOWED_PLUGIN_KEYS = {
    "$schema", "name", "displayName", "description", "version", "disabled", "logo",
    "suggestedPrompts", "skills", "author", "homepage", "repository",
    "license", "keywords", "extensions",
}


def validate_plugin_dir(plugin_dir: str | Path) -> list[str]:
    """Validate native Antigravity plugin layout, manifests, hooks, sidecar, agents, and skills."""
    root = Path(plugin_dir).resolve()
    errors: list[str] = []

    manifest_path = root / "plugin.json"
    if not manifest_path.exists():
        return [f"Missing plugin.json at {manifest_path}"]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"Invalid JSON in plugin.json: {exc}"]

    unknown = set(manifest.keys()) - _ALLOWED_PLUGIN_KEYS
    if unknown:
        errors.append(f"plugin.json has unexpected keys (additionalProperties=false): {sorted(unknown)}")
    name = manifest.get("name", "")
    if not isinstance(name, str) or not _PLUGIN_NAME_RE.match(name):
        errors.append(f"plugin.json name {name!r} must match kebab-case")
    logo = manifest.get("logo")
    if logo and not (root / logo).exists():
        errors.append(f"plugin.json logo path missing: {logo}")
    prompts = manifest.get("suggestedPrompts", [])
    if len(prompts) > 3:
        errors.append("plugin.json suggestedPrompts must have at most 3 items")

    hooks_path = root / "hooks.json"
    if hooks_path.exists():
        try:
            hooks = json.loads(hooks_path.read_text(encoding="utf-8"))
            for group_name, spec in hooks.items():
                for evt in ("PreToolUse", "PostToolUse"):
                    for entry in spec.get(evt, []):
                        if "matcher" not in entry or "hooks" not in entry:
                            errors.append(f"hooks.json {group_name}.{evt} entry missing matcher/hooks wrapper")
                for evt in ("SessionStart", "PreInvocation", "PostInvocation", "Stop"):
                    for entry in spec.get(evt, []):
                        if "command" not in entry:
                            errors.append(f"hooks.json {group_name}.{evt} entry missing command")
        except (json.JSONDecodeError, AttributeError) as exc:
            errors.append(f"Invalid hooks.json: {exc}")

    mcp_path = root / "mcp_config.json"
    if mcp_path.exists():
        try:
            mcp_cfg = json.loads(mcp_path.read_text(encoding="utf-8"))
            if "mcpServers" not in mcp_cfg or not isinstance(mcp_cfg["mcpServers"], dict):
                errors.append("mcp_config.json missing mcpServers object")
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid mcp_config.json: {exc}")

    sidecar_path = root / "sidecars" / "watchdog" / "sidecar.json"
    if sidecar_path.exists():
        try:
            sc = json.loads(sidecar_path.read_text(encoding="utf-8"))
            if not (sc.get("command") or sc.get("builtin")):
                errors.append("sidecar.json must specify command or builtin")
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid sidecar.json: {exc}")

    skills_dir = root / "skills"
    if skills_dir.exists():
        for sd in sorted(skills_dir.iterdir()):
            if not sd.is_dir():
                continue
            skill_md = sd / "SKILL.md"
            if not skill_md.exists():
                errors.append(f"Missing SKILL.md in {sd}")
                continue
            text = skill_md.read_text(encoding="utf-8")
            if not text.startswith("---\n") or f"name: {sd.name}" not in text:
                errors.append(f"{skill_md} missing valid YAML frontmatter matching folder name {sd.name!r}")

    agents_dir = root / "agents"
    if agents_dir.exists():
        for ad in sorted(agents_dir.glob("*.md")):
            text = ad.read_text(encoding="utf-8")
            if not text.startswith("---\n") or "name:" not in text or "description:" not in text:
                errors.append(f"{ad} missing YAML frontmatter (name/description)")

    for script_name in ("run_mcp.py", "hook_runner.py", "run_watchdog.py"):
        sp = root / "scripts" / script_name
        if not sp.exists():
            errors.append(f"Missing entrypoint script: {sp}")

    return errors


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="autopilot", description="Project Autopilot CLI")
    parser.add_argument("--data-dir", default=None, help="Override persistent AUTOPILOT_DATA_DIR")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Initialize workspace profile, stack detection, and learned rules")
    p_init.add_argument("workspace", nargs="?", default=".")
    p_init.add_argument("--mode", choices=("learning", "auto"), default="learning")
    p_init.add_argument("--init-git", action="store_true")

    p_status = sub.add_parser("status", help="Show workspace autopilot status")
    p_status.add_argument("workspace", nargs="?", default=".")

    p_scan = sub.add_parser("scan", help="Run prompt-injection-safe Habit Scanner")
    p_scan.add_argument("workspace", nargs="?", default=".")

    p_task = sub.add_parser("task", help="Manage tasks")
    task_sub = p_task.add_subparsers(dest="task_cmd", required=True)
    p_tadd = task_sub.add_parser("add")
    p_tadd.add_argument("title")
    p_tadd.add_argument("--workspace", default=".")
    p_tadd.add_argument("--phase", choices=("diagnosis", "plan", "implementation", "verification"), default="implementation")
    p_tadd.add_argument("--kind", choices=("feature", "bugfix", "refactor", "chore", "research"), default="feature")
    p_tadd.add_argument("--priority", type=int, default=100)
    p_tadd.add_argument("--pinned", action="store_true")
    p_tadd.add_argument("--verify", default=None)
    p_tlist = task_sub.add_parser("list")
    p_tlist.add_argument("--workspace", default=".")
    p_tlist.add_argument("--status", default=None)

    p_wt = sub.add_parser("worktree", help="Create or list isolated git worktrees")
    wt_sub = p_wt.add_subparsers(dest="wt_cmd", required=True)
    p_wt_add = wt_sub.add_parser("create")
    p_wt_add.add_argument("task_id")
    p_wt_add.add_argument("--workspace", default=".")
    p_wt_list = wt_sub.add_parser("list")
    p_wt_list.add_argument("--workspace", default=".")

    p_learn = sub.add_parser("learn", help="Sync rules or mine Git history")
    p_learn.add_argument("workspace", nargs="?", default=".")
    p_learn.add_argument("--sync-rules", action="store_true")

    p_lesson = sub.add_parser("lesson", help="Record, end, toggle, or search scoped lessons")
    lesson_sub = p_lesson.add_subparsers(dest="lesson_cmd", required=True)
    p_lrec = lesson_sub.add_parser("record")
    p_lrec.add_argument("--id", required=True, dest="lesson_id")
    p_lrec.add_argument("--kind", choices=("general_preference", "project_decision", "temporary_instruction", "exception"), required=True)
    p_lrec.add_argument("--scope", choices=("general", "project", "task"), default="project")
    p_lrec.add_argument("--target", default=None)
    p_lrec.add_argument("--words", required=True)
    p_lrec.add_argument("--interpretation", required=True)
    p_lrec.add_argument("--applies-when", required=True)
    p_lrec.add_argument("--reason", default="Recorded via CLI.")
    p_lrec.add_argument("--ends-when", default=None)
    p_lrec.add_argument("--expires-at", default=None)
    p_lend = lesson_sub.add_parser("end")
    p_lend.add_argument("lesson_id")
    p_lend.add_argument("--evidence", required=True)
    p_ltog = lesson_sub.add_parser("toggle")
    p_ltog.add_argument("lesson_id")
    p_ltog.add_argument("--disable", action="store_true")
    p_lsrc = lesson_sub.add_parser("search")
    p_lsrc.add_argument("query")
    p_lsrc.add_argument("--workspace", default=None)
    p_lsrc.add_argument("--limit", type=int, default=10)

    p_review = sub.add_parser("review", help="Respond to a learning-mode review proposal")
    p_review.add_argument("run_number", type=int)
    p_review.add_argument("decision", choices=("approve", "correct", "skip"))
    p_review.add_argument("--words", default="")
    p_review.add_argument("--interpretation", default="")

    p_del = sub.add_parser("delegate", help="Immediately dispatch a task even in learning mode")
    p_del.add_argument("task_id")

    p_mode = sub.add_parser("mode", help="Set workspace mode (learning/auto)")
    p_mode.add_argument("mode", choices=("learning", "auto"))
    p_mode.add_argument("--workspace", default=".")

    p_daemon = sub.add_parser("daemon", help="Run Zero-Token Watchdog loop")
    p_daemon.add_argument("--workspace", default=None)
    p_daemon.add_argument("--interval", type=int, default=60)
    p_daemon.add_argument("--once", action="store_true")

    p_mcp = sub.add_parser("serve-mcp", help="Run MCP server (stdio or streamable-http)")
    p_mcp.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    p_mcp.add_argument("--host", default="127.0.0.1")
    p_mcp.add_argument("--port", type=int, default=8765)
    p_mcp.add_argument("--bearer-token", default=os.environ.get("AUTOPILOT_MCP_TOKEN"))
    p_mcp.add_argument("--allowed-host", action="append", dest="allowed_hosts")
    p_mcp.add_argument("--allowed-origin", action="append", dest="allowed_origins")

    p_sync = sub.add_parser("sync-workspace", help="Export rules, stdlib hooks, skills, and agents for Remote Agents")
    p_sync.add_argument("workspace", nargs="?", default=".")
    p_sync.add_argument("--no-skills", action="store_true")
    p_sync.add_argument("--no-agents", action="store_true")

    p_sysd = sub.add_parser("export-systemd", help="Generate systemd units for VPS deployment")
    p_sysd.add_argument("--workspace", default=".")
    p_sysd.add_argument("--output", default="./deploy/systemd")
    p_sysd.add_argument("--host", default="127.0.0.1")
    p_sysd.add_argument("--port", type=int, default=8765)

    p_rmcp = sub.add_parser("export-remote-mcp", help="Print Remote Agents Streamable HTTP mcp_config.json snippet")
    p_rmcp.add_argument("--url", required=True)
    p_rmcp.add_argument("--token-var", default="AUTOPILOT_MCP_TOKEN")

    p_dash = sub.add_parser("dashboard", help="Export zero-network HTML dashboard")
    p_dash.add_argument("workspace", nargs="?", default=".")
    p_dash.add_argument("--output", default=None)

    p_val = sub.add_parser("validate", help="Validate plugin manifest, hooks, MCP config, sidecar, skills, and agents")
    p_val.add_argument("plugin_dir", nargs="?", default=".")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.cmd == "validate":
        errors = validate_plugin_dir(args.plugin_dir)
        if errors:
            for err in errors:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1
        print(json.dumps({"valid": True, "plugin_dir": str(Path(args.plugin_dir).resolve())}, indent=2))
        return 0

    if args.cmd == "export-remote-mcp":
        print(json.dumps(generate_remote_mcp_config(args.url, token_var=args.token_var), indent=2))
        return 0

    cfg = AutopilotConfig.load(args.data_dir)
    store = ProfileStore(cfg)
    db = AutopilotDB(cfg.db_path)

    if args.cmd == "init":
        ws = Path(args.workspace).resolve()
        git = GitWorktreeManager(ws)
        git_inited = git.init_git_repo() if args.init_git else False
        project = scan_workspace(ws, mode=args.mode)
        db.upsert_project(project)
        created = store.ensure_starter_profile()
        mined = learn_from_git_history(ws, store, db)
        rules = sync_learned_rules(ws, store, db, max_bytes=cfg.guardrails.max_rules_bytes)
        print(
            json.dumps(
                {
                    "project": project.model_dump(mode="json"),
                    "git_initialized": git_inited,
                    "created_profile_files": created,
                    "mined_git_lessons": [l.id for l in mined],
                    "rules": rules,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    if args.cmd == "status":
        ws = str(Path(args.workspace).resolve())
        proj = db.get_project(ws)
        print(
            json.dumps(
                {
                    "workspace": ws,
                    "project": proj.model_dump(mode="json") if proj else None,
                    "task_counts": db.task_status_counts(ws),
                    "graduation": store.load_graduation().model_dump(mode="json"),
                    "token_savings": db.token_savings_summary(ws),
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    if args.cmd == "scan":
        print(json.dumps(scan_recent_habits(args.workspace, store, db), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "task":
        if args.task_cmd == "add":
            task = db.create_task(
                TaskRecord(
                    id="",
                    workspace_path=str(Path(args.workspace).resolve()),
                    title=args.title,
                    phase=args.phase,
                    kind=args.kind,
                    priority=args.priority,
                    pinned=args.pinned,
                    verification_command=args.verify,
                )
            )
            print(json.dumps(task.model_dump(mode="json"), indent=2, ensure_ascii=False))
        else:
            tasks = db.list_tasks(args.workspace, status=args.status)
            print(json.dumps([t.model_dump(mode="json") for t in tasks], indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "worktree":
        git = GitWorktreeManager(args.workspace)
        if args.wt_cmd == "create":
            info = git.create_worktree(args.task_id)
            if db.get_task(args.task_id):
                db.update_task(
                    args.task_id,
                    git_branch=str(info["branch"]),
                    worktree_path=str(info["worktree_path"]),
                    allocated_port=int(info["port"]),
                )
            print(json.dumps(info, indent=2))
        else:
            print(json.dumps(git.list_worktrees(), indent=2))
        return 0

    if args.cmd == "learn":
        ws = Path(args.workspace).resolve()
        mined = learn_from_git_history(ws, store, db)
        out: dict[str, object] = {"mined_git_lessons": [l.id for l in mined]}
        if args.sync_rules:
            out["rules"] = sync_learned_rules(ws, store, db, max_bytes=cfg.guardrails.max_rules_bytes)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "lesson":
        if args.lesson_cmd == "record":
            lesson = ScopedLesson(
                id=args.lesson_id,
                kind=args.kind,
                scope=args.scope,
                target=args.target,
                operator_words=args.words,
                interpretation=args.interpretation,
                reason=args.reason,
                applies_when=args.applies_when,
                ends_when=args.ends_when,
                expires_at=datetime.fromisoformat(args.expires_at) if args.expires_at else None,
            )
            store.record_lesson(lesson)
            db.index_lesson(lesson)
            print(json.dumps(lesson.model_dump(mode="json"), indent=2, ensure_ascii=False))
        elif args.lesson_cmd == "end":
            lesson = store.end_lesson(args.lesson_id, args.evidence)
            db.index_lesson(lesson)
            print(json.dumps(lesson.model_dump(mode="json"), indent=2, ensure_ascii=False))
        elif args.lesson_cmd == "toggle":
            lesson = store.toggle_lesson(args.lesson_id, disabled=args.disable)
            db.index_lesson(lesson)
            print(json.dumps(lesson.model_dump(mode="json"), indent=2, ensure_ascii=False))
        else:
            hits = db.search_lessons(args.query, workspace_path=args.workspace, active_only=True, limit=args.limit)
            print(json.dumps([h.model_dump(mode="json") for h in hits], indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "review":
        engine = WatchdogEngine(cfg, db, store)
        res = engine.handle_review_decision(
            run_number=args.run_number,
            decision=args.decision,
            operator_words=args.words,
            interpretation=args.interpretation,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "delegate":
        engine = WatchdogEngine(cfg, db, store)
        print(json.dumps(engine.delegate_task(args.task_id), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "mode":
        ws = str(Path(args.workspace).resolve())
        proj = db.get_project(ws) or scan_workspace(ws, mode=args.mode)
        updated = db.upsert_project(proj.model_copy(update={"mode": args.mode}))
        print(json.dumps(updated.model_dump(mode="json"), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "daemon":
        ws = str(Path(args.workspace).resolve()) if args.workspace else None
        engine = WatchdogEngine(cfg, db, store)
        if args.once:
            res = engine.tick(workspace_path=ws, interval_minutes=max(1, args.interval // 60))
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            engine.run_forever(workspace_path=ws, interval_seconds=args.interval)
        return 0

    if args.cmd == "serve-mcp":
        from .mcp_server import run_stdio, run_streamable_http

        if args.transport == "stdio":
            run_stdio(cfg)
        else:
            run_streamable_http(
                cfg,
                host=args.host,
                port=args.port,
                bearer_token=args.bearer_token,
                allowed_hosts=args.allowed_hosts,
                allowed_origins=args.allowed_origins,
            )
        return 0

    if args.cmd == "sync-workspace":
        res = sync_workspace_for_remote(
            args.workspace,
            cfg,
            store,
            db,
            copy_skills=not args.no_skills,
            copy_agents=not args.no_agents,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "export-systemd":
        res = generate_systemd_units(
            workspace_path=args.workspace,
            output_dir=args.output,
            python_bin=sys.executable,
            data_dir=cfg.data_dir,
            port=args.port,
            host=args.host,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "dashboard":
        path = export_dashboard(args.workspace, db, store, output_path=args.output)
        print(json.dumps({"dashboard_path": str(path)}, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
