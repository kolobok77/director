#!/usr/bin/env python3
"""Fast fail-open entrypoint for Antigravity lifecycle hooks (camelCase protojson)."""

from __future__ import annotations

import json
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


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            sys.stdout.write("{}")
            return 0
        payload = json.loads(raw)
        from project_autopilot.hooks_handler import handle_hook_event

        result = handle_hook_event(payload)
        sys.stdout.write(json.dumps(result, ensure_ascii=False))
    except Exception as exc:
        print(f"[project-autopilot hook error] {exc}", file=sys.stderr)
        sys.stdout.write("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
