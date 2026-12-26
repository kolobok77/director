#!/usr/bin/env python3
"""Entrypoint for the Project Autopilot local stdio MCP server."""

from __future__ import annotations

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
        import mcp  # noqa: F401
        import pydantic  # noqa: F401
    except ImportError:
        os.execv(str(VENV_PYTHON), [str(VENV_PYTHON), *sys.argv])

from project_autopilot.config import AutopilotConfig
from project_autopilot.mcp_server import run_stdio

if __name__ == "__main__":
    run_stdio(AutopilotConfig.load())
