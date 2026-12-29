"""Sprint speed gates: unhealthy exit blocking, stuck circuit breakers, interrupt backoff."""

from __future__ import annotations

import hashlib
import re
import time
from typing import Any, Dict, Optional, Set

# Exits that must not promote In Progress → QA / Code Review.
UNHEALTHY_LANE_ADVANCE_EXITS = frozenset(
    {
        "phase_cycle_cap",
        "ollama_fallback",
        "tool_failure_stop",
        "interrupted",
        "max_iterations",
        "max_iterations_after_writes",
        "plan_exhausted",
        "read_only_no_edits",
        "command_repeat_no_progress",
        "duplicate_tool",
        "step_timeout",
        "explore_budget_exhausted",
        "patch_budget_exhausted",
        "completed_text_only",
        "completed_with_writes_no_advance",
        "lint_stay_in_progress",
        "tool_output_echo",
        "identical_write_loop",
        "empty_generation_timeout",
        "llm_call_failed",
        "text_rejection_loop",
        "safety_refusal",
        "meta_refusal",
        "dev_step_wall",
    }
)

# Write-success exits that may advance after a clean lint pass or a passing verify.
LINT_OK_ADVANCE_EXITS = frozenset(
    {
        "max_iterations_after_writes",
        "completed_with_writes",
    }
)

NO_WRITE_STALL_EXITS = frozenset(
    {
        "explore_budget_exhausted",
        "duplicate_tool",
        "empty_generation_timeout",
        "llm_call_failed",
    }
)

# Write (or patch) exits that still leave the card In Progress — count toward stall park.
STALL_NO_ADVANCE_EXITS = frozenset(
    {
        "max_iterations_after_writes",
        "identical_write_loop",
        "completed_with_writes_no_advance",
        "patch_budget_exhausted",
    }
)

# Consecutive bad exits that feed the stuck-card circuit breaker.
CIRCUIT_BREAKER_EXITS = frozenset(
    {
        "phase_cycle_cap",
        "max_iterations",
        "tool_failure_stop",
        "plan_exhausted",
        "explore_budget_exhausted",
        "patch_budget_exhausted",
        "duplicate_tool",
        "ollama_fallback",
        "read_only_no_edits",
        "completed_text_only",
        "completed_with_writes_no_advance",
        "po_clarification_incomplete",
        "po_generation_truncated",
        "empty_generation_timeout",
        "llm_call_failed",
        "text_rejection_loop",
        "safety_refusal",
        "meta_refusal",
        "dev_step_wall",
        "step_timeout",
        "interrupted",
    }
)

# Auto-sprint early-interrupt storm detection.
_interrupt_streak: int = 0
_interrupt_backoff_until: float = 0.0


def reset_interrupt_backoff_state() -> None:
    global _interrupt_streak, _interrupt_backoff_until
    _interrupt_streak = 0
    _interrupt_backoff_until = 0.0


def unhealthy_exit_blocks_lane_advance(
    exit_reason: Optional[str],
    ws: Optional[Dict[str, Any]] = None,
    *,
    writes_succeeded: int = 0,
    lint_clean: bool = False,
    verify_passed: bool = False,
) -> bool:
    """True when Dev must stay In Progress despite prior writes."""
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    if ws.get("forceCompleteOnUnhealthyExit"):
        return False
    reason = str(exit_reason or "").strip().lower()
    if not reason:
        return False
    if (
        reason in LINT_OK_ADVANCE_EXITS
        and int(writes_succeeded or 0) > 0
        and (lint_clean or verify_passed)
    ):
        return False
    return reason in UNHEALTHY_LANE_ADVANCE_EXITS


def provisional_dev_exit_reason(
    *,
    agent_result: Optional[str],
    tools_used: Optional[Set[str]] = None,
    lane_before: str = "In Progress",
    lane_after: str = "In Progress",
) -> str:
    """Derive exit reason before lane moves (same rules as finalize)."""
    from backend.services.step_diagnostics import derive_exit_reason

    return derive_exit_reason(
        agent_result=agent_result,
        tools_used=tools_used,
        lane_before=lane_before,
        lane_after=lane_after,
    )


def patch_fingerprint(path: str, old_text: str = "", summary: str = "") -> str:
    """Stable fingerprint for identical failed apply_patch attempts."""
    raw = f"{str(path or '').replace(chr(92), '/')}|{old_text}|{summary}"
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]


def record_failed_patch_fingerprint(task: Dict[str, Any], fingerprint: str) -> int:
    """Track identical patch failures across steps on a card. Returns consecutive count."""
    if not isinstance(task, dict) or not fingerprint:
        return 0
    prev = str(task.get("lastFailedPatchFingerprint") or "")
    if prev == fingerprint:
        count = int(task.get("identicalPatchFailCount") or 0) + 1
    else:
        count = 1
        task["lastFailedPatchFingerprint"] = fingerprint
    task["identicalPatchFailCount"] = count
    return count


def clear_patch_fingerprint(task: Dict[str, Any]) -> None:
    if not isinstance(task, dict):
        return
    task.pop("lastFailedPatchFingerprint", None)
    task.pop("identicalPatchFailCount", None)
    task.pop("lastSuccessWriteFingerprint", None)
    task.pop("identicalSuccessWriteCount", None)


def record_consecutive_bad_exit(
    task: Dict[str, Any],
    exit_reason: Optional[str],
    *,
    progress_made: bool = False,
    writes_succeeded: int = 0,
) -> int:
    """Increment consecutive unhealthy exits; reset on healthy completion."""
    if not isinstance(task, dict):
        return 0
    reason = str(exit_reason or "").strip().lower()
    if reason == "completed_with_writes" and not progress_made:
        reason = "completed_with_writes_no_advance"
    _record_no_write_stall(
        task,
        reason,
        writes_succeeded=writes_succeeded,
        progress_made=progress_made,
    )
    _record_empty_generation_backoff(task, reason, progress_made=progress_made)
    if reason in CIRCUIT_BREAKER_EXITS:
        try:
            from backend.services.card_lint_scope import foreign_lint_only_stall

            if foreign_lint_only_stall(task):
                return int(task.get("consecutiveBadExits") or 0)
        except Exception:
            pass
        prev = str(task.get("lastCircuitExitReason") or "")
        if prev == reason or prev in CIRCUIT_BREAKER_EXITS:
            count = int(task.get("consecutiveBadExits") or 0) + 1
        else:
            count = 1
        task["consecutiveBadExits"] = count
        task["lastCircuitExitReason"] = reason
        return count
    # Healthy / lane-progress exits clear the streak.
    if (reason == "completed_with_writes" and progress_made) or reason == "po_clarified" or not reason:
        task["consecutiveBadExits"] = 0
        task.pop("lastCircuitExitReason", None)
        clear_patch_fingerprint(task)
        return 0
    return int(task.get("consecutiveBadExits") or 0)


def _record_no_write_stall(
    task: Dict[str, Any],
    reason: str,
    *,
    writes_succeeded: int = 0,
    progress_made: bool = False,
) -> None:
    if progress_made:
        task["consecutiveNoWriteStall"] = 0
        return
    if reason in NO_WRITE_STALL_EXITS and int(writes_succeeded or 0) == 0:
        task["consecutiveNoWriteStall"] = int(task.get("consecutiveNoWriteStall") or 0) + 1
        return
    if reason in STALL_NO_ADVANCE_EXITS:
        task["consecutiveNoWriteStall"] = int(task.get("consecutiveNoWriteStall") or 0) + 1
        return
    if int(writes_succeeded or 0) > 0:
        return
    if reason and reason not in CIRCUIT_BREAKER_EXITS:
        task["consecutiveNoWriteStall"] = 0


def _record_empty_generation_backoff(
    task: Dict[str, Any],
    reason: str,
    *,
    progress_made: bool = False,
) -> None:
    if progress_made:
        task.pop("emptyGenBackoffUntil", None)
        task["consecutiveEmptyGen"] = 0
        return
    if reason in ("empty_generation_timeout", "llm_call_failed"):
        task["emptyGenBackoffUntil"] = time.time() + EMPTY_GEN_BACKOFF_SEC
        count = int(task.get("consecutiveEmptyGen") or 0) + 1
        task["consecutiveEmptyGen"] = count
        if count >= 2:
            latch_needs_po_auto_skip(task, reason=f"repeated {reason}")
        return
    task.pop("emptyGenBackoffUntil", None)
    task["consecutiveEmptyGen"] = 0


def empty_gen_should_skip(task: Dict[str, Any]) -> bool:
    """True while a card is in the post-empty-generation GPU cool-off."""
    if not isinstance(task, dict):
        return False
    try:
        until = float(task.get("emptyGenBackoffUntil") or 0)
    except (TypeError, ValueError):
        return False
    return until > time.time()


def no_write_stall_should_park(
    task: Dict[str, Any], ws: Optional[Dict[str, Any]] = None
) -> bool:
    """True after consecutive explore-exhaust / duplicate-tool steps with no write."""
    if not isinstance(task, dict):
        return False
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    limit = max(2, int(ws.get("maxConsecutiveNoWriteStall") or 2))
    return int(task.get("consecutiveNoWriteStall") or 0) >= limit


def identical_write_loop_should_park(task: Dict[str, Any]) -> bool:
    """True when the last Dev step stopped on the same-file rewrite loop."""
    return last_step_exit_reason(task) == "identical_write_loop"


def same_next_task_should_park(
    task: Dict[str, Any], ws: Optional[Dict[str, Any]] = None
) -> bool:
    """True when the next unit of work is identical to the last visit with no progress."""
    from backend.services.card_ledger import same_next_task_should_park as _same

    return _same(task, ws)


def circuit_breaker_should_trip(task: Dict[str, Any], ws: Optional[Dict[str, Any]] = None) -> tuple[bool, str]:
    """
    Return (trip, reason) when the card should stop endless In Progress retries.
    Trips on consecutive bad exits OR identical apply_patch failures across steps.
    """
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    if not ws.get("enableStuckCircuitBreaker", True):
        return False, ""
    max_bad = max(1, int(ws.get("circuitBreakerMaxBadExits") or 3))
    max_patch = max(1, int(ws.get("circuitBreakerIdenticalPatchFails") or 3))
    bad = int(task.get("consecutiveBadExits") or 0)
    patch_fails = int(task.get("identicalPatchFailCount") or 0)
    if bad >= max_bad:
        return True, (
            f"Circuit breaker: {bad} consecutive unhealthy exits "
            f"({task.get('lastCircuitExitReason') or 'unknown'})"
        )
    if patch_fails >= max_patch:
        return True, (
            f"Circuit breaker: identical apply_patch failed {patch_fails} times — "
            "split the card or change approach"
        )
    return False, ""


def latch_needs_po_auto_skip(task: Dict[str, Any], *, reason: str = "") -> None:
    """Stop auto-sprint from re-picking this Needs PO card after empty/incomplete loops."""
    if not isinstance(task, dict):
        return
    task["poAutoSkip"] = True
    if reason:
        task["poAutoSkipReason"] = str(reason)[:300]


def needs_po_title_key(task: Dict[str, Any]) -> str:
    import re

    title = str(task.get("title") or task.get("id") or "")
    return re.sub(r"\s+", " ", title.lower()).strip()[:120]


def needs_po_shadows_in_progress(
    task: Dict[str, Any], board: Optional[Dict[str, Any]] = None
) -> bool:
    """Skip PO when the same title is already In Progress (duplicate card churn)."""
    if not isinstance(task, dict):
        return False
    from backend import state

    board = board if board is not None else state.SHARED_BOARD
    key = needs_po_title_key(task)
    if not key:
        return False
    for ip in board.get("In Progress") or []:
        if isinstance(ip, dict) and needs_po_title_key(ip) == key:
            return True
    return False


def needs_po_should_skip_auto(
    task: Dict[str, Any], ws: Optional[Dict[str, Any]] = None
) -> bool:
    if not isinstance(task, dict):
        return False
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    if needs_po_shadows_in_progress(task):
        return True
    if task.get("phaseCycleCapReached"):
        return True
    if task.get("poAutoSkip"):
        meta = task.get("meta") or {}
        if ws.get("planRunSkipPoWhenActionable") and (
            meta.get("mvpLastRun") or meta.get("mvpFrozen")
        ):
            try:
                from backend.services.po_clarification import task_has_ready_spec

                if task_has_ready_spec(task):
                    return False
            except Exception:
                pass
        return True
    if empty_gen_should_skip(task):
        return True
    trip, reason = circuit_breaker_should_trip(task, ws)
    if trip:
        if not task.get("circuitBreakerPoRetryUsed"):
            return False
        return True
    return False


def mark_needs_po_circuit_retry(task: Dict[str, Any]) -> None:
    """Consume the one allowed PO pass after a circuit breaker trip."""
    if isinstance(task, dict):
        task["circuitBreakerPoRetryUsed"] = True


def try_park_circuit_breaker_needs_po(
    task_id: str, task: Dict[str, Any], ws: Optional[Dict[str, Any]] = None
) -> bool:
    """After PO retry is exhausted, park to Needs User instead of silent skip."""
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    if not task.get("circuitBreakerPoRetryUsed"):
        return False
    trip, reason = circuit_breaker_should_trip(task, ws)
    if not trip or task.get("circuitBreakerParked"):
        return False
    try:
        from backend.services.sprint_service import _try_move_to_needs_user_with_reason

        msg = reason or "Circuit breaker — split the card or reset the Developer visit latch."
        parked, _ = _try_move_to_needs_user_with_reason(
            task_id, task, msg, kind="stuck_loop"
        )
        if parked:
            task["circuitBreakerParked"] = True
        return parked
    except Exception:
        return False


DEV_STALL_FORCE_PATCH_EXITS = frozenset(
    {
        "read_only_no_edits",
        "explore_budget_exhausted",
        "duplicate_tool",
        "text_rejection_loop",
        "llm_call_failed",
    }
)

_FORCE_PATCH_EXITS = DEV_STALL_FORCE_PATCH_EXITS
IDENTICAL_SUCCESS_WRITE_LIMIT = 2
EMPTY_GEN_BACKOFF_SEC = 120


def last_step_exit_reason(task: Dict[str, Any]) -> str:
    if not isinstance(task, dict):
        return ""
    outcome = task.get("lastStepOutcome") or {}
    if not isinstance(outcome, dict):
        return ""
    return str(outcome.get("exitReason") or outcome.get("stopReason") or "").strip().lower()


def stuck_is_explore_without_write(task: Dict[str, Any]) -> bool:
    """True when the last Dev step burned explore tools and never wrote."""
    if not isinstance(task, dict):
        return False
    if last_step_exit_reason(task) == "explore_budget_exhausted":
        return True
    return str(task.get("lastCircuitExitReason") or "").strip().lower() == (
        "explore_budget_exhausted"
    )


def should_force_patch_next_dev_step(task: Dict[str, Any]) -> bool:
    if not isinstance(task, dict):
        return False
    if task.get("forcePatchNextDevStep"):
        return True
    if stuck_is_explore_without_write(task):
        return True
    return last_step_exit_reason(task) in _FORCE_PATCH_EXITS


_REPLACE_SIZE_RE = re.compile(r"replace\s+(\d+)\s+chars", re.I)


def successful_write_size(
    *, summary: str = "", old_text: str = "", new_text: str = ""
) -> int:
    """Replace-size or content length — not the full patch text."""
    match = _REPLACE_SIZE_RE.search(str(summary or ""))
    if match:
        return int(match.group(1))
    if new_text:
        return len(new_text)
    if old_text:
        return len(old_text)
    return 0


def successful_write_fingerprint(
    path: str, *, summary: str = "", old_text: str = "", new_text: str = ""
) -> str:
    """Fingerprint a successful write by path + replace size so similar rewrites trip."""
    path_n = str(path or "").replace("\\", "/")
    size = successful_write_size(summary=summary, old_text=old_text, new_text=new_text)
    raw = f"{path_n}|{size}"
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]


def record_successful_write_fingerprint(task: Dict[str, Any], fingerprint: str) -> int:
    """Track identical successful writes across steps. Returns consecutive count."""
    if not isinstance(task, dict) or not fingerprint:
        return 0
    prev = str(task.get("lastSuccessWriteFingerprint") or "")
    if prev == fingerprint:
        count = int(task.get("identicalSuccessWriteCount") or 0) + 1
    else:
        count = 1
        task["lastSuccessWriteFingerprint"] = fingerprint
    task["identicalSuccessWriteCount"] = count
    return count


def identical_write_loop_reached(
    task: Dict[str, Any], ws: Optional[Dict[str, Any]] = None
) -> bool:
    if not isinstance(task, dict):
        return False
    limit = IDENTICAL_SUCCESS_WRITE_LIMIT
    if ws is None:
        try:
            from backend.services.workflow_settings import get_workflow_settings

            ws = get_workflow_settings()
        except Exception:
            ws = {}
    try:
        limit = max(2, int((ws or {}).get("identicalSuccessWriteLimit") or IDENTICAL_SUCCESS_WRITE_LIMIT))
    except (TypeError, ValueError):
        limit = IDENTICAL_SUCCESS_WRITE_LIMIT
    return int(task.get("identicalSuccessWriteCount") or 0) >= limit


def note_early_interrupt(
    *,
    exit_reason: Optional[str],
    ollama_call_count: int,
    duration_ms: int,
    tool_call_count: int = 0,
    ws: Optional[Dict[str, Any]] = None,
) -> float:
    """
    Track fast zero-work failures. Returns seconds to sleep before the next
    auto-sprint tick (0 = no backoff).
    """
    global _interrupt_streak, _interrupt_backoff_until
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    if not ws.get("enableAutoSprintInterruptBackoff", True):
        return 0.0

    reason = str(exit_reason or "").strip().lower()
    early = (
        reason in (CIRCUIT_BREAKER_EXITS | {"interrupted", "step_timeout"})
        and int(ollama_call_count or 0) == 0
        and int(tool_call_count or 0) == 0
        and int(duration_ms or 0) < int(ws.get("interruptEarlyMaxMs") or 30000)
    )
    if not early:
        _interrupt_streak = 0
        _interrupt_backoff_until = 0.0
        return 0.0

    _interrupt_streak += 1
    base = float(ws.get("autoSprintInterruptBackoffSec") or 5)
    max_backoff = float(ws.get("autoSprintInterruptBackoffMaxSec") or 120)
    # Exponential: base * 2^(streak-1), capped.
    delay = min(max_backoff, base * (2 ** max(0, _interrupt_streak - 1)))
    _interrupt_backoff_until = time.monotonic() + delay
    return delay


def remaining_interrupt_backoff_sec() -> float:
    remaining = _interrupt_backoff_until - time.monotonic()
    return max(0.0, remaining)


def note_zero_work_exit(
    watchdog: Dict[str, Any],
    *,
    task_id: str,
    exit_reason: str,
    ollama_call_count: int,
    tool_call_count: int,
    ws: Optional[Dict[str, Any]] = None,
) -> bool:
    """Return True when a third consecutive identical zero-work exit must pause."""
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    if not ws.get("enableZeroWorkRetryWatchdog", True):
        watchdog.clear()
        return False
    key = (str(task_id or ""), str(exit_reason or "").strip().lower())
    zero_work = bool(
        key[0]
        and key[1]
        and int(ollama_call_count or 0) == 0
        and int(tool_call_count or 0) == 0
    )
    if not zero_work:
        watchdog.clear()
        return False
    if key[1] == "dev_precheck_skip" and key[0]:
        try:
            from backend.agents.task_context import find_task_by_id

            task = find_task_by_id(key[0])
            if isinstance(task, dict) and task.get("forcePatchNextDevStep"):
                watchdog.clear()
                return False
        except Exception:
            pass
    if watchdog.get("key") == key:
        watchdog["streak"] = int(watchdog.get("streak") or 0) + 1
    else:
        watchdog["key"] = key
        watchdog["streak"] = 1
    maximum = max(1, int(ws.get("zeroWorkRetryWatchdogMax") or 3))
    return int(watchdog["streak"]) >= maximum


def phase_cycle_cap_reached(cycle: int, ws: Optional[Dict[str, Any]] = None) -> bool:
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    cap = max(1, int(ws.get("maxDevPhaseCyclesPerCard") or 12))
    return int(cycle or 0) > cap


def _stored_phase_cycle(task: Dict[str, Any]) -> int:
    """Read the durable graph cycle without consulting global progress state."""
    progress = task.get("lastStepProgress")
    if not isinstance(progress, dict):
        return 0
    graph = progress.get("devPhaseGraph") or progress.get("dev_phase_graph")
    if not isinstance(graph, dict):
        return 0
    try:
        return max(0, int(graph.get("cycle") or 0))
    except (TypeError, ValueError):
        return 0


def maybe_unlatch_dev_for_forced_patch(task: Dict[str, Any]) -> bool:
    """One-shot visit-cap reset so a queued Forced Patch can run on lint/file-fix cards."""
    if not task.get("phaseCycleCapReached"):
        return False
    if not task.get("forcePatchNextDevStep"):
        return False
    if task.get("forcePatchUnlatchUsed"):
        return False
    from backend.services.file_blocker import is_file_blocker_wait
    from backend.services.needs_user_guard import is_lint_wall_card

    if not (is_lint_wall_card(task) or is_file_blocker_wait(task)):
        return False
    reset_dev_cycle_latch(task)
    task["forcePatchUnlatchUsed"] = True
    return True


def begin_dev_step(
    task: Dict[str, Any],
    ws: Optional[Dict[str, Any]] = None,
) -> tuple[int, bool]:
    """
    Increment the card-level Dev visit exactly once per sprint Dev handler.
    Returns (visit_count, capped). A latched card never increments again.
    """
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    maybe_unlatch_dev_for_forced_patch(task)
    if task.get("phaseCycleCapReached"):
        return int(task.get("devStepCount") or 0), True

    prior = max(
        int(task.get("devStepCount") or 0),
        int(task.get("devPhaseCycle") or 0),
        _stored_phase_cycle(task),
    )
    visit = prior + 1
    task["devStepCount"] = visit
    task["devPhaseCycle"] = visit
    cap = max(1, int(ws.get("maxDevStepsPerCard") or ws.get("maxDevPhaseCyclesPerCard") or 12))
    if visit > cap:
        from datetime import datetime

        task["phaseCycleCapReached"] = True
        task["phaseCycleCapAt"] = visit
        task["phaseCycleCapReason"] = f"Developer visit budget exceeded ({visit}>{cap})"
        task["phaseCycleCapTimestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return visit, True
    return visit, False


def reset_dev_cycle_latch(task: Dict[str, Any]) -> None:
    """Explicit recovery reset; never called by ordinary PO/lane bounces."""
    task["devStepCount"] = 0
    task["devPhaseCycle"] = 0
    task["stuckLoops"] = 0
    task["phaseCycleCapReached"] = False
    task["phaseCycleCapAt"] = None
    task["phaseCycleCapReason"] = None
    task["phaseCycleCapTimestamp"] = None
    task["latchedRecoveryAttempted"] = False
    task["consecutiveNoWriteStall"] = 0
    task["parkFailed"] = False
    task.pop("forcePatchUnlatchUsed", None)
    task["poAutoSkip"] = False
    task.pop("poAutoSkipReason", None)
    task["consecutiveBadExits"] = 0
    task["identicalPatchFailCount"] = 0
    task.pop("lastCircuitExitReason", None)
    task["consecutiveEmptyGen"] = 0
    task.pop("emptyGenBackoffUntil", None)
    task.pop("devDeferredUntilStep", None)
    task.pop("lastRefusalDiagnosis", None)
    from backend.services.needs_user_guard import clear_needs_user_reason_hash

    clear_needs_user_reason_hash(task)
    progress = task.get("lastStepProgress")
    if isinstance(progress, dict):
        for graph_key in ("devPhaseGraph", "dev_phase_graph"):
            graph = progress.get(graph_key)
            if isinstance(graph, dict):
                graph["cycle"] = 0


def task_needs_sprint_stall_reset(
    task: Dict[str, Any], ws: Optional[Dict[str, Any]] = None
) -> bool:
    """True when batch stall reset should clear latch/circuit fields on this card."""
    if not isinstance(task, dict):
        return False
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    if task.get("forcePatchNextDevStep"):
        return True
    if int(task.get("consecutiveNoWriteStall") or 0) > 0:
        return True
    if task.get("phaseCycleCapReached"):
        return True
    if task.get("poAutoSkip"):
        return True
    if int(task.get("identicalPatchFailCount") or 0) > 0:
        return True
    if int(task.get("consecutiveBadExits") or 0) > 0:
        return True
    if task.get("latchedRecoveryAttempted"):
        return True
    trip, _ = circuit_breaker_should_trip(task, ws)
    return trip


def clear_sprint_stall_fields(task: Dict[str, Any]) -> None:
    """Reset latch/circuit counters and allow PO split retry."""
    reset_dev_cycle_latch(task)
    task.pop("circuitBreakerPoRetryUsed", None)
    task.pop("circuitBreakerParked", None)
    task.pop("splitAttemptedOnStuck", None)
    task.pop("devDeferredUntilStep", None)
    task.pop("lastRefusalDiagnosis", None)
