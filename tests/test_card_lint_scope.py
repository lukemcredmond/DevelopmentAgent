"""Regression tests for card-scoped lint and lint unblock plan."""

from types import SimpleNamespace

from backend.services.agent_efficiency import is_developer_tool_capable, resolve_step_model
from backend.services.card_lint_scope import (
    apply_scoped_lint_to_task,
    card_has_owned_lint_to_fix,
    card_scoped_diagnostics,
    foreign_lint_only_stall,
    task_owned_source_paths,
)
from backend.services.lint_fanout import maybe_fanout_lint_diagnostics
from backend.services.sprint_speed_gates import record_consecutive_bad_exit
from backend.services.workflow_settings import reset_workflow_settings, save_workflow_settings


def test_card_scoped_diagnostics_filters_foreign_files():
    task = {
        "id": "T1",
        "title": "Implement main",
        "files": [{"path": "lib/main.dart", "action": "read"}],
    }
    diags = [
        {"file": "lib/main.dart", "message": "error a", "line": 1},
        {"file": "lib/pages/NotePage.dart", "message": "error b", "line": 2},
    ]
    scoped = card_scoped_diagnostics(task, diags)
    assert len(scoped) == 1
    assert scoped[0]["file"] == "lib/main.dart"


def test_apply_scoped_lint_foreign_project_debt_is_clean():
    task = {
        "id": "T2",
        "files": [{"path": "lib/main.dart"}],
    }
    cmd = SimpleNamespace(
        outcome="lint_findings",
        diagnostics=[
            {"file": "lib/services/database.dart", "message": "x", "line": 1},
            {"file": "lib/services/database.dart", "message": "y", "line": 2},
        ],
    )
    owned, scoped_clean, project_dirty = apply_scoped_lint_to_task(task, cmd)
    assert scoped_clean is True
    assert project_dirty is True
    assert owned == []
    assert task.get("projectLintFindingsCount") == 2
    assert task.get("lastCommandDiagnostics") == []


def test_foreign_lint_only_stall_skips_circuit_breaker():
    task = {
        "projectLintFindingsCount": 50,
        "lastCommandDiagnostics": [],
        "consecutiveBadExits": 1,
    }
    assert foreign_lint_only_stall(task) is True
    count = record_consecutive_bad_exit(task, "tool_failure_stop")
    assert count == 1


def test_implementer_fanout_spawns_cards():
    reset_workflow_settings()
    save_workflow_settings(
        {
            "executionProfile": "implementer",
            "implementerMaxLintFanoutCards": 2,
            "lintFanoutThreshold": 2,
            "maxInCardLintFixes": 1,
        }
    )
    task = {"id": "PARENT", "title": "Feature", "files": [{"path": "lib/a.dart"}]}
    diags = [
        {"file": "lib/a.dart", "severity": "error", "message": "m1", "line": 1},
        {"file": "lib/b.dart", "severity": "error", "message": "m2", "line": 1},
        {"file": "lib/c.dart", "severity": "error", "message": "m3", "line": 1},
    ]
    from backend import state
    from backend.bootstrap import initialize

    initialize()
    state.SHARED_BOARD.setdefault("Backlog", [])
    out = maybe_fanout_lint_diagnostics(task, diags)
    assert out.get("skipped") != "fanout_disabled"


def test_resolve_explore_rejects_rnj():
    reset_workflow_settings()
    save_workflow_settings(
        {
            "singleModelMode": "off",
            "enablePhaseModelRouting": True,
            "devExploreModel": "essentialai/rnj-1:latest",
            "devPatchModel": "qwen2.5-coder:7b",
        }
    )
    model, reason = resolve_step_model(
        role="Developer",
        phase="explore",
        primary_model="essentialai/rnj-1:latest",
    )
    assert is_developer_tool_capable(model)
    assert "explore" in reason or "coder" in reason or model != "essentialai/rnj-1:latest"


def test_card_has_owned_lint_to_fix():
    assert card_has_owned_lint_to_fix({"lastCommandDiagnostics": [{"file": "a.dart"}]})
    assert not card_has_owned_lint_to_fix({"lastCommandDiagnostics": []})


def test_task_owned_excludes_pubspec():
    paths = task_owned_source_paths(
        {"files": [{"path": "pubspec.yaml"}, {"path": "lib/foo.dart"}]}
    )
    assert "pubspec.yaml" not in paths
    assert "lib/foo.dart" in paths
