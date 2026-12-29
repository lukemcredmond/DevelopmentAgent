"""Owning-file decomposition, one-owner enforcement, and duplicate merge."""

import json

from backend import state
from backend.agents.task_context import find_task_by_id, init_new_task
from backend.bootstrap import initialize
from backend.services.board_duplicate_audit import run_auto_duplicate_merge
from backend.services.board_service import append_backlog_tasks
from backend.services.feature_service import build_epics_json_from_plan_outline
from backend.services.feature_similarity import merge_duplicate_into_canonical, reset_sprint_merge_counters
from backend.services.sprint_diagnostics_rollup import build_sprint_diagnostics_rollup


def _clear_board():
    state.SHARED_BOARD.clear()
    for lane in (
        "Features",
        "Backlog",
        "Pending Approval",
        "Refinement",
        "In Progress",
        "Needs PO",
        "Needs User",
        "Blocked",
        "Code Review",
        "QA",
        "Done",
    ):
        state.SHARED_BOARD[lane] = []


def test_fallback_epic_emits_single_owning_file_child_not_core_flow_pair():
    outline = """## Proposed epics
- Meal library — browse saved meals
"""
    raw = build_epics_json_from_plan_outline(outline)
    epics = json.loads(raw)["epics"]
    assert len(epics) == 1
    children = epics[0]["children"]
    assert len(children) == 1
    titles = [c["title"] for c in children]
    assert all("core flow" not in t.lower() for t in titles)
    assert all("edge cases and polish" not in t.lower() for t in titles)
    assert children[0].get("owningFile")


def test_collapse_children_with_same_owning_file(monkeypatch):
    monkeypatch.setattr(
        "backend.services.owning_file.derive_owning_file_for_plan_child",
        lambda hint, epic, outline="": ("lib/pages/shared.dart", True),
    )
    outline = """## Proposed epics
1. **Core app scaffold** — foundation

## Epic details

### Epic: Core app scaffold

- **Suggested child cards:** "Screen A"; "Screen B"
"""
    raw = build_epics_json_from_plan_outline(outline)
    children = json.loads(raw)["epics"][0]["children"]
    assert len(children) == 1
    ac = children[0].get("acceptanceCriteria") or []
    assert len(ac) >= 2


def test_merge_duplicate_unions_ac_and_writes_history():
    initialize()
    reset_sprint_merge_counters()
    _clear_board()
    canonical = init_new_task(
        {
            "id": "T-CANON",
            "title": "Settings screen",
            "description": "Base spec",
            "acceptanceCriteria": ["Loads settings"],
            "status": "Backlog",
            "workType": "implementation",
            "owningFile": "lib/pages/settings.dart",
            "writePaths": ["lib/pages/settings.dart"],
        }
    )
    state.SHARED_BOARD["Backlog"] = [canonical]
    duplicate = {
        "id": "T-DUP",
        "title": "Settings polish",
        "description": "Add theme toggle",
        "acceptanceCriteria": ["Theme toggle persists"],
        "owningFile": "lib/pages/settings.dart",
    }
    changed, ok = merge_duplicate_into_canonical(duplicate, canonical)
    assert ok is True
    assert "acceptanceCriteria" in changed
    live = find_task_by_id("T-CANON")
    assert live is not None
    ac_text = " ".join(live.get("acceptanceCriteria") or []).lower()
    assert "theme toggle" in ac_text
    pid = state.CURRENT_PROJECT_ID
    rows = state.storage.get_task_field_changelog(pid, "T-CANON", "acceptanceCriteria", limit=5)
    assert any(r.get("source") == "duplicate_merge" for r in rows)


def test_merge_refused_after_dev_started():
    initialize()
    _clear_board()
    canonical = init_new_task(
        {
            "id": "T-BUSY",
            "title": "Busy card",
            "description": "Already in dev",
            "acceptanceCriteria": ["A"],
            "status": "Backlog",
            "workType": "implementation",
        }
    )
    canonical["devStepCount"] = 2
    state.SHARED_BOARD["Backlog"] = [canonical]
    duplicate = {
        "title": "Extra AC",
        "acceptanceCriteria": ["B"],
    }
    changed, ok = merge_duplicate_into_canonical(duplicate, canonical)
    assert ok is False
    assert changed == []
    live = find_task_by_id("T-BUSY")
    assert live.get("acceptanceCriteria") == ["A"]


def test_append_backlog_merges_second_card_for_same_owning_file():
    initialize()
    _clear_board()
    owner = init_new_task(
        {
            "id": "T-OWNER",
            "title": "Database service",
            "description": "Owns db layer",
            "acceptanceCriteria": ["Opens database"],
            "status": "Backlog",
            "workType": "implementation",
            "owningFile": "lib/services/database.dart",
            "writePaths": ["lib/services/database.dart"],
        }
    )
    state.SHARED_BOARD["Backlog"] = [owner]

    msg = append_backlog_tasks(
        [
            {
                "title": "Also database",
                "description": "Add migration helper",
                "acceptanceCriteria": ["Migration runs"],
                "workType": "implementation",
                "requiresDev": True,
                "owningFile": "lib/services/database.dart",
            }
        ]
    )

    assert "Merged duplicate" in msg or "Do not recreate" in msg
    assert len(state.SHARED_BOARD["Backlog"]) == 1
    live = find_task_by_id("T-OWNER")
    ac_blob = " ".join(live.get("acceptanceCriteria") or []).lower()
    assert "migration" in ac_blob


def test_auto_duplicate_merge_exact_title():
    initialize()
    reset_sprint_merge_counters()
    _clear_board()
    keep = init_new_task(
        {
            "id": "T-KEEP",
            "title": "Handle export edge cases",
            "description": "Long spec " * 10,
            "acceptanceCriteria": ["AC1"],
            "status": "Needs PO",
        }
    )
    dup = init_new_task(
        {
            "id": "T-DUP",
            "title": "Handle export edge cases",
            "description": "Extra export notes",
            "acceptanceCriteria": ["AC2"],
            "status": "Needs PO",
        }
    )
    state.SHARED_BOARD["Needs PO"] = [keep, dup]
    result = run_auto_duplicate_merge()
    assert "T-DUP" in result.get("mergedTaskIds", [])
    live_keep = find_task_by_id("T-KEEP")
    assert live_keep is not None
    ac = " ".join(live_keep.get("acceptanceCriteria") or [])
    assert "AC1" in ac and "AC2" in ac
    live_dup = find_task_by_id("T-DUP")
    assert live_dup is not None
    assert live_dup.get("status") == "Done"


def test_rollup_includes_owning_file_metrics():
    initialize()
    reset_sprint_merge_counters()
    _clear_board()
    task = init_new_task(
        {
            "id": "T-1",
            "title": "Page",
            "status": "Backlog",
            "owningFile": "lib/pages/home.dart",
            "newFile": True,
            "writePaths": ["lib/pages/home.dart"],
            "workType": "implementation",
        }
    )
    state.SHARED_BOARD["Backlog"] = [task]
    rollup = build_sprint_diagnostics_rollup(limit=5, since_hours=1)
    assert rollup.get("distinctOwningFiles") == 1
    assert rollup.get("newFilesCreated") == 1
    assert rollup.get("filesWithMultipleOwners") == {}
