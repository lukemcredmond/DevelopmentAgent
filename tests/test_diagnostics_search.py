"""Diagnostics search API helper."""

from __future__ import annotations

import json

from backend import state
from backend.services.diagnostics_search import search_diagnostics


def test_search_finds_step_by_exit_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "backend.services.diagnostics_search.diagnostics_dir",
        lambda _pid: tmp_path,
    )
    monkeypatch.setattr(state, "CURRENT_PROJECT_ID", "p")
    step_file = tmp_path / "step-abc-20250101.json"
    step_file.write_text(
        json.dumps(
            {
                "taskId": "card-1",
                "traceId": "tr",
                "exitReason": "unique_exit_marker_xyz",
                "agent": "Developer",
            }
        ),
        encoding="utf-8",
    )
    hits = search_diagnostics(query="unique_exit_marker_xyz", limit=5, since_hours=999)
    assert len(hits) == 1
    assert hits[0]["taskId"] == "card-1"