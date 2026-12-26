#!/usr/bin/env python3
"""Entrypoint for the Project Autopilot Zero-Token Watchdog sidecar / daemon."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
VENV_PYTHON = PLUGIN_ROOT / ".venv" / "bin" / "python"
SRC_DIR = PLUGIN_ROOT / "src"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

if VENV_PYTHON.exists() and Path(sys.executable).resolve() != VENV_PYTHON.resolve():
    try:
        import pydantic  # noqa: F401
    except ImportError:
        os.execv(str(VENV_PYTHON), [str(VENV_PYTHON), *sys.argv])

from project_autopilot.config import AutopilotConfig
from project_autopilot.db import AutopilotDB
from project_autopilot.profile_store import ProfileStore
from project_autopilot.watchdog import WatchdogEngine


def main() -> int:
    parser = argparse.ArgumentParser(description="Project Autopilot Watchdog")
    parser.add_argument("--workspace", default=None)
    parser.add_argument("--interval", type=int, default=60)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    cfg = AutopilotConfig.load()
    store = ProfileStore(cfg)
    db = AutopilotDB(cfg.db_path)
    engine = WatchdogEngine(cfg, db, store)
    ws = args.workspace
    if ws and ws.startswith("file://"):
        ws = ws[len("file://") :]
    engine.run_forever(workspace_path=ws, interval_seconds=args.interval, max_ticks=1 if args.once else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
