"""Harness NDJSON event stream."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend import state
from backend.services import harness_events


@pytest.fixture
def harness_ndjson(tmp_path, monkeypatch):
    path = tmp_path / "harness-events.ndjson"
    monkeypatch.setattr(state, "CURRENT_PROJECT_ID", "test-proj")
    monkeypatch.setattr(
        "backend.services.harness_events.get_workflow_settings",
        lambda: {
            "enableHarnessEventStream": True,
            "harnessEventStreamPath": str(path),
        },
    )
    captured: list = []
    monkeypatch.setattr(
        "backend.services.harness_events.publish_event",
        lambda t, d: captured.append((t, d)),
    )
    return path, captured


def test_synthetic_step_event_order(harness_ndjson):
    path, captured = harness_ndjson
    harness_events.emit_session_start(
        trace_id="tr1",
        task_id="c1",
        agent="Developer",
        lane="In Progress",
    )
    harness_events.emit_turn_start(iteration=1, max_iterations=8, agent="Developer")
    harness_events.emit_tool_harness(
        "tool_start",
        event_id="e1",
        task_id="c1",
        agent="Developer",
        tool_name="read_file",
        tool_args={"path": "a.py"},
        source="agent",
    )
    harness_events.emit_tool_harness(
        "tool_end",
        event_id="e1",
        task_id="c1",
        agent="Developer",
        tool_name="read_file",
        tool_success=True,
        duration_ms=12,
        source="agent",
    )
    harness_events.emit_usage_delta(iteration=1, prompt_tokens=100, eval_tokens=20)
    harness_events.emit_turn_end(iteration=1, max_iterations=8, tool_calls=["read_file"])
    harness_events.emit_session_end(
        trace_id="tr1",
        task_id="c1",
        exit_reason="completed_with_writes",
        ok=True,
        duration_ms=5000,
    )

    lines = path.read_text(encoding="utf-8").strip().split("\n")
    assert len(lines) >= 6
    events = [json.loads(ln)["event"] for ln in lines]
    assert events[0] == "session_start"
    assert "turn_start" in events
    assert events.count("tool_start") == events.count("tool_end")
    assert captured[0][0] == "harness_event"
    assert captured[0][1]["event"] == "session_start"