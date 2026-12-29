"""Dev harness modes: full Scrum vs lean claw-analog-style loop."""

from __future__ import annotations

from typing import Any, Dict, Optional

LEAN_DEV_TOOL_NAMES = frozenset(
    {
        "read_file",
        "grep",
        "glob_file_search",
        "list_dir",
        "search_code",
        "semantic_search",
        "apply_patch",
        "write_file",
        "run_command",
        "run_test",
        "update_board",
    }
)


def dev_harness_mode(ws: Optional[Dict[str, Any]] = None) -> str:
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    mode = str(ws.get("devHarnessMode") or "scrum").strip().lower()
    return "lean" if mode == "lean" else "scrum"


def is_lean_dev_harness(ws: Optional[Dict[str, Any]] = None) -> bool:
    return dev_harness_mode(ws) == "lean"


def lean_step_requested() -> bool:
    from backend import state

    return bool(getattr(state, "LEAN_HARNESS_STEP", False))


def effective_lean_harness(ws: Optional[Dict[str, Any]] = None) -> bool:
    return is_lean_dev_harness(ws) or lean_step_requested()