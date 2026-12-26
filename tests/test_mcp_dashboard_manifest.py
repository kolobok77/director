"""Tests for MCP v2 in-memory client, Streamable HTTP Bearer auth, zero-network dashboard, and manifest validation."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from mcp import Client

from project_autopilot.cli import validate_plugin_dir
from project_autopilot.dashboard import generate_dashboard_html
from project_autopilot.mcp_server import build_streamable_http_app, create_mcp_server


@pytest.mark.anyio
async def test_mcp_v2_in_memory_tools(autopilot_env, git_repo: Path) -> None:
    cfg, _, _ = autopilot_env
    server = create_mcp_server(cfg)
    async with Client(server, raise_exceptions=True) as client:
        init_res = await client.call_tool("autopilot_init_project", {"workspace_path": str(git_repo), "mode": "learning"})
        assert not init_res.is_error
        init_data = json.loads(init_res.content[0].text)
        assert init_data["project"]["test_command"] == "pytest"

        add_res = await client.call_tool(
            "autopilot_add_task",
            {"workspace_path": str(git_repo), "title": "Implement health endpoint", "phase": "implementation"},
        )
        assert not add_res.is_error

        lesson_res = await client.call_tool(
            "autopilot_record_lesson",
            {
                "lesson_id": "mcp-1",
                "kind": "general_preference",
                "scope": "general",
                "operator_words": "Prefer small focused PRs.",
                "interpretation": "Keep pull requests concise and scoped.",
                "applies_when": "Preparing changes for review.",
            },
        )
        assert not lesson_res.is_error

        search_res = await client.call_tool("autopilot_search_memory", {"query": "focused PRs"})
        if search_res.structured_content and "result" in search_res.structured_content:
            hits = search_res.structured_content["result"]
        else:
            parsed = [json.loads(c.text) for c in search_res.content]
            hits = parsed[0] if len(parsed) == 1 and isinstance(parsed[0], list) else parsed
        assert any(h["id"] == "mcp-1" for h in hits)

        dash_res = await client.call_tool("autopilot_export_dashboard", {"workspace_path": str(git_repo)})
        dash_path = Path(json.loads(dash_res.content[0].text)["dashboard_path"])
        assert dash_path.exists()


@pytest.mark.anyio
async def test_streamable_http_bearer_auth_and_health(autopilot_env) -> None:
    cfg, _, _ = autopilot_env
    app = build_streamable_http_app(cfg, bearer_token="super-secret-token")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as client:
        health = await client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}

        unauth = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert unauth.status_code == 401

        wrong = await client.post(
            "/mcp",
            headers={"Authorization": "Bearer wrong"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert wrong.status_code == 401


def test_dashboard_is_zero_network_and_escapes_html(autopilot_env, git_repo: Path) -> None:
    _, store, db = autopilot_env
    html_text = generate_dashboard_html(git_repo, db, store)
    assert "http://" not in html_text and "https://" not in html_text
    assert "Audit Logs &amp; Verdicts" in html_text
    assert "Focus / DAG / Worktrees" in html_text
    assert "Scoped Learnings &amp; Profile" in html_text
    assert "Traces &amp; Token Savings" in html_text


def test_plugin_manifest_and_layout_valid() -> None:
    plugin_root = Path(__file__).resolve().parents[1]
    errors = validate_plugin_dir(plugin_root)
    assert errors == []
