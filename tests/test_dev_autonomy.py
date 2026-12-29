"""Dev autonomy tiers and plan mode."""

from __future__ import annotations

import pytest

from backend import state
from backend.services.dev_autonomy import check_tool_allowed, plan_mode_active


@pytest.fixture(autouse=True)
def reset_plan_state():
    state.PLAN_HARNESS_STEP = False
    state.DEV_STEP_READ_ONLY_NO_EDITS = False
    yield
    state.PLAN_HARNESS_STEP = False
    state.DEV_STEP_READ_ONLY_NO_EDITS = False


def test_low_autonomy_blocks_arbitrary_run_command(monkeypatch):
    monkeypatch.setattr(
        "backend.services.dev_autonomy.get_workflow_settings",
        lambda: {
            "devAutonomyLevel": "low",
            "devAgentMode": "build",
            "commandAllowlist": [],
        },
    )
    ok, msg = check_tool_allowed(
        agent_role="Developer",
        tool_name="run_command",
        arguments={"command": "curl http://evil.example"},
    )
    assert ok is False
    assert "devAutonomyLevel=low" in msg


def test_plan_mode_blocks_write_file(monkeypatch):
    state.PLAN_HARNESS_STEP = True
    ok, msg = check_tool_allowed(agent_role="Developer", tool_name="write_file", arguments={})
    assert ok is False
    assert "plan" in msg.lower()
    assert plan_mode_active() is True