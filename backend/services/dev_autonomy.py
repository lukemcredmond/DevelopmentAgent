"""Dev autonomy tiers and plan-only (read-only) mode."""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from backend import state
from backend.services.workflow_settings import get_workflow_settings

_WRITE_TOOLS = frozenset({"apply_patch", "write_file", "delete_file"})
_READ_TOOLS = frozenset(
    {
        "read_file",
        "list_dir",
        "grep",
        "glob_file_search",
        "codebase_search",
    }
)

_ANALYZE_PREFIXES = (
    "flutter analyze",
    "dart analyze",
    "npm run lint",
    "npm test",
    "pytest",
    "ruff check",
    "dotnet build",
    "dotnet test",
)


def normalized_autonomy_level(ws: Optional[Dict[str, Any]] = None) -> str:
    ws = ws or get_workflow_settings()
    level = str(ws.get("devAutonomyLevel") or "high").strip().lower()
    if level not in ("low", "medium", "high"):
        return "high"
    return level


def normalized_dev_agent_mode(ws: Optional[Dict[str, Any]] = None) -> str:
    ws = ws or get_workflow_settings()
    mode = str(ws.get("devAgentMode") or "build").strip().lower()
    if mode not in ("build", "plan"):
        return "build"
    return mode


def plan_mode_active(ws: Optional[Dict[str, Any]] = None) -> bool:
    if getattr(state, "PLAN_HARNESS_STEP", False):
        return True
    if state.DEV_STEP_READ_ONLY_NO_EDITS:
        return True
    return normalized_dev_agent_mode(ws) == "plan"


def phase_caps_for_autonomy(ws: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
    level = normalized_autonomy_level(ws)
    if level == "low":
        return {"exploreMax": 2, "patchMax": 3, "verifyMax": 2}
    if level == "medium":
        return {"exploreMax": 3, "patchMax": 4, "verifyMax": 2}
    return {"exploreMax": 3, "patchMax": 4, "verifyMax": 2}


def _run_command_allowed_low(command: str, ws: Dict[str, Any]) -> bool:
    cmd = str(command or "").strip().lower()
    if not cmd:
        return False
    for prefix in _ANALYZE_PREFIXES:
        if cmd.startswith(prefix):
            return True
    for allowed in ws.get("commandAllowlist") or []:
        if cmd.startswith(str(allowed).strip().lower()):
            return True
    return False


def check_tool_allowed(
    *,
    agent_role: str,
    tool_name: str,
    arguments: Optional[Dict[str, Any]] = None,
    ws: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, str]:
    """Return (ok, error_message). Non-Developer agents are not restricted here."""
    if agent_role != "Developer":
        return True, ""
    ws = ws or get_workflow_settings()
    args = arguments or {}
    name = str(tool_name or "").strip()

    if plan_mode_active(ws) and name in _WRITE_TOOLS:
        return (
            False,
            f"Error: devAgentMode=plan blocks {name} for this step. "
            "Use read_file/grep/list_dir and reply with NOTES + target file list only.",
        )

    level = normalized_autonomy_level(ws)
    if level == "low" and name == "run_command":
        if not _run_command_allowed_low(str(args.get("command") or ""), ws):
            return (
                False,
                "Error: devAutonomyLevel=low allows run_command only for analyze/test allowlist commands. "
                "Raise devAutonomyLevel to medium or high to run other commands.",
            )
    return True, ""


def apply_plan_mode_to_step_state(ws: Optional[Dict[str, Any]] = None) -> None:
    if plan_mode_active(ws):
        state.DEV_STEP_READ_ONLY_NO_EDITS = True

def autonomy_snapshot(ws: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    ws = ws or get_workflow_settings()
    return {
        "devAutonomyLevel": normalized_autonomy_level(ws),
        "devAgentMode": normalized_dev_agent_mode(ws),
        "planModeActive": plan_mode_active(ws),
        "phaseCaps": phase_caps_for_autonomy(ws),
    }