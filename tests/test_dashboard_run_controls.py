"""Tests for the dashboard's run-control helpers (manual Main, AUTO_RUN, status)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from tools.config_dashboard import core


def _workflow_list(state: str = "active") -> list[dict]:
    return [
        {"id": 1, "name": "CI", "state": "active", "path": ".github/workflows/ci.yml"},
        {"id": 2, "name": "Keep Alive", "state": "active", "path": ".github/workflows/keep-alive.yml"},
        {"id": 3, "name": "Send emails daily", "state": state, "path": ".github/workflows/main.yml"},
        {"id": 4, "name": "Test", "state": "active", "path": ".github/workflows/test.yml"},
    ]


def _runs() -> list[dict]:
    return [
        {
            "databaseId": 49975500851,
            "workflowName": "Test",
            "displayTitle": "Test",
            "status": "completed",
            "conclusion": "success",
            "event": "workflow_dispatch",
            "headSha": "31f9e8b0000000000000000000000000000000000",
            "createdAt": "2026-12-17T04:25:04Z",
            "updatedAt": "2026-12-17T04:32:00Z",
            "url": "https://github.com/owner/repo/actions/runs/49975500851",
        },
        {
            "databaseId": 49980000000,
            "workflowName": "Send emails daily",
            "displayTitle": "Send emails daily",
            "status": "completed",
            "conclusion": "success",
            "event": "schedule",
            "headSha": "31f9e8b0000000000000000000000000000000000",
            "createdAt": "2026-12-17T05:00:00Z",
            "updatedAt": "2026-12-17T05:12:00Z",
            "url": "https://github.com/owner/repo/actions/runs/49980000000",
        },
        {
            "databaseId": 49970000000,
            "workflowName": "CI",
            "displayTitle": "CI",
            "status": "completed",
            "conclusion": "success",
            "event": "push",
            "headSha": "31f9e8b",
            "createdAt": "2026-12-17T04:21:01Z",
            "updatedAt": "2026-12-17T04:21:57Z",
            "url": "https://github.com/owner/repo/actions/runs/49970000000",
        },
        {
            "databaseId": 49990000000,
            "workflowName": "Test",
            "displayTitle": "Test",
            "status": "in_progress",
            "conclusion": "",
            "event": "workflow_dispatch",
            "headSha": "31f9e8b",
            "createdAt": "2026-12-17T06:00:00Z",
            "updatedAt": "2026-12-17T06:00:10Z",
            "url": "https://github.com/owner/repo/actions/runs/49990000000",
        },
    ]


def test_get_schedule_info_uses_main_workflow_cron():
    now = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)
    info = core.get_schedule_info(now)
    assert info["cron"] == "0 22 * * *"
    assert info["label"] == "每天 22:00 UTC（北京时间 06:00）"
    assert info["next_run_utc"] == "2026-12-17T22:00:00Z"

    after = core.get_schedule_info(datetime(2026, 12, 17, 23, 0, tzinfo=timezone.utc))
    assert after["next_run_utc"] == "2026-12-18T22:00:00Z"


def test_trigger_main_run_calls_workflow_dispatch(monkeypatch):
    seen: list[list[str]] = []

    def fake_gh(args, *, input_text=None, timeout=90):
        seen.append(list(args))
        return ""

    monkeypatch.setattr(core, "_gh", fake_gh)
    result = core.trigger_main_run(repo="owner/repo")
    assert result["ok"] is True
    assert seen == [["workflow", "run", "main.yml", "--repo", "owner/repo", "--ref", "main"]]
    assert result["url"] == "https://github.com/owner/repo/actions/workflows/main.yml"


def test_get_run_status_filters_runs_and_reflects_disabled_auto_run(monkeypatch):
    def fake_gh(args, *, input_text=None, timeout=90):
        if args[:2] == ["workflow", "list"]:
            return json.dumps(_workflow_list())
        if args[:2] == ["variable", "list"]:
            return json.dumps([{"name": "AUTO_RUN", "value": "false"}, {"name": "CUSTOM_CONFIG", "value": "x"}])
        if args[:2] == ["run", "list"]:
            return json.dumps(_runs())
        raise AssertionError(args)

    monkeypatch.setattr(core, "_gh", fake_gh)
    status = core.get_run_status(repo="owner/repo")
    assert status["ok"] is True
    assert status["auto_run"]["variable_enabled"] is False
    assert status["auto_run"]["workflow_state"] == "active"
    assert status["auto_run"]["enabled"] is False
    assert status["auto_run"]["schedule"]["cron"] == "0 22 * * *"
    assert status["warnings"] == []
    # CI is filtered out, remaining runs are newest first, and Test/Main are labeled.
    assert [r["id"] for r in status["runs"]] == [49990000000, 49980000000, 49975500851]
    assert [r["kind"] for r in status["runs"]] == ["test", "main", "test"]
    assert status["runs"][1]["conclusion"] == "success"
    assert [w["name"] for w in status["workflows"]] == ["CI", "Keep Alive", "Send emails daily", "Test"]


def test_get_run_status_defaults_to_enabled_when_variable_absent_and_disabled_workflow_blocks_it(monkeypatch):
    state = {"workflow_state": "active"}

    def fake_gh(args, *, input_text=None, timeout=90):
        if args[:2] == ["workflow", "list"]:
            return json.dumps(_workflow_list(state["workflow_state"]))
        if args[:2] == ["variable", "list"]:
            return json.dumps([])
        if args[:2] == ["run", "list"]:
            return json.dumps([])
        raise AssertionError(args)

    monkeypatch.setattr(core, "_gh", fake_gh)
    status = core.get_run_status(repo="owner/repo")
    assert status["auto_run"]["variable_enabled"] is True
    assert status["auto_run"]["enabled"] is True

    state["workflow_state"] = "disabled_manually"
    status = core.get_run_status(repo="owner/repo")
    assert status["auto_run"]["variable_enabled"] is True
    assert status["auto_run"]["workflow_state"] == "disabled_manually"
    assert status["auto_run"]["enabled"] is False


def test_get_run_status_tolerates_gh_failures_as_warnings(monkeypatch):
    def fake_gh(args, *, input_text=None, timeout=90):
        if args[:2] == ["workflow", "list"]:
            return json.dumps(_workflow_list())
        if args[:2] == ["variable", "list"]:
            return json.dumps([])
        if args[:2] == ["run", "list"]:
            raise core.DashboardError("gh run list failed")
        raise AssertionError(args)

    monkeypatch.setattr(core, "_gh", fake_gh)
    status = core.get_run_status(repo="owner/repo")
    assert status["runs"] == []
    assert any("读取运行记录失败" in w for w in status["warnings"])
    assert status["auto_run"]["enabled"] is True


def test_set_auto_run_enabled_pause_sets_only_variable(monkeypatch):
    calls: list[list[str]] = []
    store = {"value": "true"}

    def fake_gh(args, *, input_text=None, timeout=90):
        calls.append(list(args))
        if args[:2] == ["variable", "set"]:
            store["value"] = args[args.index("--body") + 1]
            return ""
        if args[:2] == ["variable", "get"]:
            return store["value"]
        raise AssertionError(args)

    monkeypatch.setattr(core, "_gh", fake_gh)
    result = core.set_auto_run_enabled(False, repo="owner/repo")
    assert result["ok"] is True and result["enabled"] is False
    assert ["variable", "set", "AUTO_RUN", "--repo", "owner/repo", "--body", "false"] in calls
    assert not any(c[:2] == ["workflow", "enable"] for c in calls)
    assert store["value"] == "false"


def test_set_auto_run_enabled_on_enables_workflow_then_variable(monkeypatch):
    calls: list[list[str]] = []
    store = {"value": "false"}

    def fake_gh(args, *, input_text=None, timeout=90):
        calls.append(list(args))
        if args[:2] == ["workflow", "enable"]:
            return ""
        if args[:2] == ["variable", "set"]:
            store["value"] = args[args.index("--body") + 1]
            return ""
        if args[:2] == ["variable", "get"]:
            return store["value"]
        raise AssertionError(args)

    monkeypatch.setattr(core, "_gh", fake_gh)
    result = core.set_auto_run_enabled(True, repo="owner/repo")
    assert result["ok"] is True and result["enabled"] is True
    assert calls[0] == ["workflow", "enable", "main.yml", "--repo", "owner/repo"]
    assert ["variable", "set", "AUTO_RUN", "--repo", "owner/repo", "--body", "true"] in calls
    assert store["value"] == "true"


def test_main_workflow_schedule_is_gated_by_auto_run_variable():
    text = (core.REPO_ROOT / ".github" / "workflows" / "main.yml").read_text(encoding="utf-8")
    assert "github.event_name == 'workflow_dispatch'" in text
    assert "vars.AUTO_RUN != 'false'" in text
    # The guard must be on the job, so workflow_dispatch manual runs bypass it via the OR.
    assert "if: ${{ github.event_name == 'workflow_dispatch' || vars.AUTO_RUN != 'false' }}" in text
