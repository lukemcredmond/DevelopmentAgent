"""When and how to persist end-of-step lessons to agent memory."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set

# Routine healthy exits — low RAG value; skipped unless stepLessonMemoryOnSuccess is on.
SUCCESS_STOP_REASONS: Set[str] = frozenset(
    {
        "completed_with_writes",
        "completed_text_only",
        "completed",
        "task_done",
        "po_clarified",
    }
)

# Stuck / failure exits — intended for lesson memory and Dev core block bullets.
FAILURE_STOP_REASONS: Set[str] = frozenset(
    {
        "duplicate_tool",
        "tool_failure_stop",
        "step_timeout",
        "plan_exhausted",
        "read_only_no_edits",
        "text_rejection_loop",
        "max_iterations",
        "tool_budget_exhausted",
        "tool_output_echo",
        "ollama_unavailable",
        "llm_call_failed",
        "exception",
        "po_clarification_incomplete",
    }
)


def step_lesson_memory_on_success(ws: Optional[Dict[str, Any]] = None) -> bool:
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    return bool(ws.get("stepLessonMemoryOnSuccess", False))


def should_persist_step_lesson(stop_reason: str, ws: Optional[Dict[str, Any]] = None) -> bool:
    reason = str(stop_reason or "").strip() or "unknown"
    if reason in SUCCESS_STOP_REASONS:
        return step_lesson_memory_on_success(ws)
    return True


def step_lesson_category(stop_reason: str) -> str:
    reason = str(stop_reason or "").strip()
    if reason in FAILURE_STOP_REASONS:
        return "failure"
    return "fix_pattern"


def _step_lesson_is_bare_telemetry(lesson: str) -> bool:
    """True when the lesson is only stop/tools boilerplate with no actionable tail."""
    text = str(lesson or "").strip()
    if not text.startswith("Step stop=") or "; tools=[" not in text:
        return False
    if ". " not in text:
        return True
    tail = text.split(". ", 1)[1].strip()
    return len(tail) < 16


def should_merge_step_lesson_into_core_block(stop_reason: str, lesson: str) -> bool:
    """Only pin actionable failure/stuck bullets — not routine success telemetry."""
    from backend.services.tool_call_normalizer.utils import looks_like_raw_tool_markup

    reason = str(stop_reason or "").strip()
    if reason in SUCCESS_STOP_REASONS:
        return False
    if reason not in FAILURE_STOP_REASONS:
        return False
    text = str(lesson or "").strip()
    if not text or looks_like_raw_tool_markup(text):
        return False
    if _step_lesson_is_bare_telemetry(text):
        return False
    return True


def format_step_lesson_text(
    stop_reason: str,
    tools_used: Set[str],
    result_snippet: str = "",
    *,
    files: Optional[List[str]] = None,
    ws: Optional[Dict[str, Any]] = None,
) -> str:
    worked = ", ".join(sorted(tools_used)) if tools_used else "none"
    base = f"Step stop={stop_reason or 'unknown'}; tools=[{worked}]."
    reason = str(stop_reason or "").strip()
    if reason in SUCCESS_STOP_REASONS and not step_lesson_memory_on_success(ws):
        return base
    if reason in SUCCESS_STOP_REASONS:
        paths = [str(p) for p in (files or []) if str(p).strip()][:8]
        if paths:
            return f"{base} files=[{', '.join(paths)}]."
        return base
    snip = str(result_snippet or "").strip()[:240]
    if snip:
        return f"{base} {snip}"
    return base
