"""Per-step sprint diagnostics — JSON files under ~/.allhands/diagnostics/."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Set

from backend import state
from backend.config import diagnostics_dir
from backend.services.logs import add_system_log

MAX_FILES_PER_PROJECT = 50
TraceStatus = Literal["running", "complete"]

# Below this median decode rate (eval tokens / eval ms), flag slow_inference when LLM dominates wall time.
SLOW_INFERENCE_EVAL_TOK_PER_SEC = 35.0
SLOW_INFERENCE_OLLAMA_WALL_SHARE = 0.85
_WRITE_TOOLS = frozenset({"write_file", "apply_patch"})
_PATH_TOOLS = frozenset({"read_file", "list_dir", "glob_file_search", "grep"})
_FILE_SUMMARY_RE = re.compile(r"^([^\s(]+)")
_BOARD_LANE_RE = re.compile(r"→\s*(.+)$")
_TOOL_SUMMARY_OK = 300
_TOOL_SUMMARY_FAIL = 500


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _safe_task_slug(task_id: str) -> str:
    return re.sub(r"[^\w\-]", "_", task_id)[:40]


def _first_error_line(summary: str, limit: int) -> str:
    text = str(summary or "").strip()
    if not text:
        return ""
    line = text.splitlines()[0].strip() or text
    return line[:limit]


def _lane_from_board_summary(summary: str) -> Optional[str]:
    match = _BOARD_LANE_RE.search(str(summary or ""))
    if not match:
        return None
    lane = match.group(1).strip()
    return lane or None


def classify_tool_failure(name: str, summary: str) -> Optional[str]:
    text = (summary or "").lower()
    if name == "apply_patch":
        if any(k in text for k in ("mismatch", "old_text", "not found", "context", "fuzzy", "does not match")):
            return "patch_mismatch"
        if "noop" in text or "0-char replace" in text:
            return "patch_noop"
        return "patch_failed"
    if name == "run_command":
        return "command_nonzero"
    if name in _PATH_TOOLS and any(
        k in text for k in ("not found", "no such", "missing", "does not exist")
    ):
        return "path_missing"
    if name == "update_board":
        if "blocked fingerprint" in text and any(
            lane in text for lane in ("done", "→ done", "qa", "→ qa")
        ):
            return "premature_lane_advance"
        return "board_blocked"
    return None


def _write_tools_succeeded(tools_log: Optional[List[Dict[str, Any]]] = None) -> bool:
    entries = tools_log
    if entries is None:
        trace = get_active_trace()
        entries = trace.tools_log if trace else []
    for entry in entries:
        if str(entry.get("toolName") or "") in _WRITE_TOOLS and entry.get("success"):
            return True
    return False


def _is_lint_recovery_message(agent_result: Optional[str]) -> bool:
    if not agent_result:
        return False
    lower = str(agent_result).lower()
    return (
        "staying in progress" in lower
        and ("lint/tool" in lower or "not moving to needs user" in lower)
    )


def _is_dev_precheck_skip_message(agent_result: Optional[str]) -> bool:
    if not agent_result:
        return False
    lower = str(agent_result).lower()
    return (
        "parking instead of another generate" in lower
        or "forced patch retry queued" in lower
        or "skipping another developer rewrite" in lower
        or "lint stall" in lower
    )


def _time_to_first_write_ms(trace: "StepDiagnosticsTracker") -> Optional[int]:
    started = _parse_ts(trace.started_at)
    if not started:
        return None
    for entry in trace.tools_log:
        name = str(entry.get("toolName") or "")
        if name not in _WRITE_TOOLS or not entry.get("success"):
            continue
        ts = _parse_ts(str(entry.get("timestamp") or ""))
        if ts:
            return max(0, int((ts - started).total_seconds() * 1000))
    return None


def _eval_tok_per_sec(eval_tokens: int, eval_ms: Optional[int]) -> Optional[float]:
    if eval_ms is None or int(eval_ms) <= 0 or int(eval_tokens) <= 0:
        return None
    return round(int(eval_tokens) / (int(eval_ms) / 1000.0), 2)


def _median_eval_tok_per_sec(calls: List[Dict[str, Any]]) -> Optional[float]:
    rates: List[float] = []
    for call in calls or []:
        if not isinstance(call, dict):
            continue
        rate = _eval_tok_per_sec(int(call.get("evalTokens") or 0), call.get("evalMs"))
        if rate is not None and rate > 0:
            rates.append(rate)
    if not rates:
        return None
    rates.sort()
    mid = len(rates) // 2
    if len(rates) % 2:
        return rates[mid]
    return round((rates[mid - 1] + rates[mid]) / 2.0, 2)


def _inference_slow_bottleneck(
    *,
    ollama_calls: List[Dict[str, Any]],
    duration_ms: int,
    ollama_ms_total: int,
) -> bool:
    if duration_ms <= 0 or not ollama_calls:
        return False
    share = float(ollama_ms_total) / float(duration_ms)
    if share < SLOW_INFERENCE_OLLAMA_WALL_SHARE:
        return False
    median = _median_eval_tok_per_sec(ollama_calls)
    return median is not None and median < SLOW_INFERENCE_EVAL_TOK_PER_SEC


def capture_inference_capacity_snapshot() -> Dict[str, Any]:
    """VRAM/capacity of the configured inference host (for step diagnostics)."""
    try:
        from backend.services.llm_capacity import resolve_inference_capacity

        return resolve_inference_capacity().to_dict()
    except Exception:
        return {"known": False, "source": "unknown"}


def _parse_ts(value: str) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _infer_primary_bottleneck(
    trace: "StepDiagnosticsTracker",
    *,
    exit_reason: Optional[str] = None,
    card_state: Optional[Dict[str, Any]] = None,
) -> str:
    kinds = {str(e.get("kind") or "") for e in trace.events if isinstance(e, dict)}
    if "backup_model_switched" in kinds:
        return "backup_model_switch"
    if "tool_calls_recovered_from_content" in kinds:
        return "markdown_tool_recovery"
    if trace.runaway_generation_aborted or "runaway_generation_aborted" in kinds:
        return "runaway_generation"
    exit_r = str(exit_reason or "")
    if exit_r in ("phase_cycle_cap", "dev_precheck_skip"):
        return "visit_cap_latch"
    if exit_r == "dev_step_wall":
        return "step_timeout"
    blocked = str(getattr(trace, "backup_switch_outcome", "") or "")
    if blocked.startswith("blocked:") and "not_coder" in blocked:
        return "backup_not_coder"
    if isinstance(card_state, dict):
        if card_state.get("phaseCycleCapReached"):
            return "visit_cap_latch"
        if int(card_state.get("identicalPatchFailCount") or 0) >= 2:
            return "patch_loop"
        lrd = card_state.get("lastRefusalDiagnosis") or {}
        cause = str(lrd.get("cause") or "")
        if cause == "missing_edit_target":
            return "missing_edit_target"
        if cause == "backup_not_coder":
            return "backup_not_coder"
    patch_fails = sum(
        1
        for e in trace.tools_log
        if isinstance(e, dict)
        and str(e.get("toolName") or "") == "apply_patch"
        and not e.get("success")
    )
    board_blocked = sum(
        1
        for e in trace.tools_log
        if isinstance(e, dict)
        and str(e.get("toolName") or "") == "update_board"
        and classify_tool_failure("update_board", str(e.get("summary") or "")) == "board_blocked"
    )
    if board_blocked >= 2 or (
        board_blocked >= 1 and exit_r in ("tool_failure_stop", "max_iterations")
    ):
        return "premature_lane_loop"
    if exit_r == "read_only_no_edits":
        eval_total = sum(int(c.get("evalTokens") or 0) for c in (trace.ollama_calls or []))
        if eval_total >= 512:
            return "text_only_generation"
    if patch_fails >= 2 or (
        exit_r in ("tool_failure_stop", "max_iterations") and patch_fails >= 1
    ):
        return "patch_loop"
    if exit_r == "max_iterations":
        return "iteration_cap"
    if trace.text_rejections >= 2:
        return "text_rejection_loop"
    if exit_r == "explore_budget_exhausted":
        return "explore_budget"
    duration_ms = int((datetime.now() - trace.started_monotonic).total_seconds() * 1000)
    ollama_ms = sum(int(c.get("durationMs") or 0) for c in (trace.ollama_calls or []))
    if _inference_slow_bottleneck(
        ollama_calls=trace.ollama_calls or [],
        duration_ms=duration_ms,
        ollama_ms_total=ollama_ms,
    ):
        return "slow_inference"
    return "none"


def infer_primary_bottleneck_from_payload(payload: Dict[str, Any]) -> str:
    """Infer bottleneck from a finalized step JSON (rollup / UI)."""
    if not isinstance(payload, dict):
        return "none"
    perf = payload.get("performanceSummary")
    if isinstance(perf, dict):
        existing = str(perf.get("primaryBottleneck") or "").strip()
        if existing and existing != "none":
            return existing
    exit_r = str(payload.get("exitReason") or "")
    ccs = payload.get("cardCumulativeState") if isinstance(payload.get("cardCumulativeState"), dict) else {}
    blocked = str(payload.get("backupSwitchOutcome") or "")
    if blocked.startswith("blocked:") and "not_coder" in blocked:
        return "backup_not_coder"
    if exit_r in ("phase_cycle_cap", "dev_precheck_skip"):
        return "visit_cap_latch"
    if ccs.get("phaseCycleCapReached"):
        return "visit_cap_latch"
    if int(ccs.get("identicalPatchFailCount") or 0) >= 2:
        return "patch_loop"
    lrd = ccs.get("lastRefusalDiagnosis") or {}
    cause = str(lrd.get("cause") or "")
    if cause == "missing_edit_target":
        return "missing_edit_target"
    if cause == "backup_not_coder":
        return "backup_not_coder"
    if exit_r == "dev_step_wall":
        return "step_timeout"
    board_blocked = 0
    for entry in payload.get("toolsLog") or []:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("toolName") or "") != "update_board":
            continue
        if classify_tool_failure("update_board", str(entry.get("summary") or "")) == "board_blocked":
            board_blocked += 1
    if board_blocked >= 2:
        return "premature_lane_loop"
    if exit_r in ("tool_failure_stop", "max_iterations"):
        if int(payload.get("toolFailures") or 0) >= 1:
            return "patch_loop" if exit_r == "tool_failure_stop" else "iteration_cap"
    if exit_r == "explore_budget_exhausted":
        return "explore_budget"
    if int(payload.get("textRejections") or 0) >= 2:
        return "text_rejection_loop"
    if str(payload.get("exitReason") or "") == "read_only_no_edits":
        if int(payload.get("evalTokensTotal") or 0) >= 512:
            return "text_only_generation"
    duration_ms = int(payload.get("durationMs") or 0)
    ollama_ms = int(payload.get("ollamaMsTotal") or 0)
    if _inference_slow_bottleneck(
        ollama_calls=[c for c in (payload.get("ollamaCalls") or []) if isinstance(c, dict)],
        duration_ms=duration_ms,
        ollama_ms_total=ollama_ms,
    ):
        return "slow_inference"
    return "none"


def build_performance_summary(
    trace: "StepDiagnosticsTracker",
    *,
    duration_ms: int,
    writes_succeeded: int,
    native_rate: float,
    exit_reason: Optional[str] = None,
    card_state: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    events = trace.events or []
    markdown_recovery = any(
        isinstance(e, dict) and e.get("kind") == "tool_calls_recovered_from_content"
        for e in events
    )
    backup_switched = any(
        isinstance(e, dict) and e.get("kind") == "backup_model_switched"
        for e in events
    )
    backup_skipped = any(
        isinstance(e, dict) and e.get("kind") == "backup_model_skipped_recovery_ok"
        for e in events
    )
    ollama_ms = sum(int(c.get("durationMs") or 0) for c in (trace.ollama_calls or []))
    median_tps = _median_eval_tok_per_sec(trace.ollama_calls or [])
    return {
        "timeToFirstWriteMs": _time_to_first_write_ms(trace),
        "markdownRecovery": markdown_recovery,
        "backupSwitched": backup_switched,
        "backupSkippedRecoveryOk": backup_skipped,
        "primaryBottleneck": _infer_primary_bottleneck(
            trace,
            exit_reason=exit_reason,
            card_state=card_state,
        ),
        "medianEvalTokPerSec": median_tps,
        "ollamaWallShare": round(ollama_ms / max(1, duration_ms), 3) if duration_ms > 0 else None,
        "fastSuccess": bool(
            writes_succeeded > 0 and native_rate >= 0.5 and duration_ms < 120_000
        ),
    }


def _apply_patch_failed_after_write(tools_log: Optional[List[Dict[str, Any]]] = None) -> bool:
    entries = tools_log
    if entries is None:
        trace = get_active_trace()
        entries = trace.tools_log if trace else []
    wrote = False
    patch_failed = False
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("toolName") or "")
        if name in _WRITE_TOOLS and entry.get("success"):
            wrote = True
        if name == "apply_patch" and not entry.get("success"):
            patch_failed = True
    return wrote and patch_failed


class StepDiagnosticsTracker:
    """Accumulates events for one sprint dev step and writes checkpoint JSON."""

    def __init__(
        self,
        *,
        task_id: str,
        task_title: str,
        agent: str,
        lane_before: str,
        file_path: Path,
    ) -> None:
        self.trace_id = uuid.uuid4().hex[:8].upper()
        self.task_id = task_id
        self.task_title = task_title
        self.agent = agent
        self.lane_before = lane_before
        self.file_path = file_path
        self.started_at = _now_str()
        self.started_monotonic = datetime.now()
        self.ollama_calls: List[Dict[str, Any]] = []
        self.tools_log: List[Dict[str, Any]] = []
        self.events: List[Dict[str, Any]] = []
        self.tools_used: Set[str] = set()
        self.plan_rejections = 0
        self.text_rejections = 0
        self.identical_text_reject_count = 0
        self.forced_tool_mode = False
        self.forced_tool_mode_effective = False
        self.text_only_turns = 0
        self.native_tool_llm_calls = 0
        self.total_llm_calls_with_tools = 0
        self.native_tool_calls_before_recovery = 0
        self.recovery_only_tool_calls = 0
        self.prompt_tokens_at_first_call: Optional[int] = None
        self.prompt_tokens_static_at_first_call: Optional[int] = None
        self.prompt_tokens_dynamic_at_first_call: Optional[int] = None
        self.workspace_root: str = ""
        self.workspace_fingerprint: str = ""
        self.step_invocation_id: str = ""
        self.runaway_generation_aborted = False
        self.llm_iterations_used = 0
        self.llm_iterations_max = 0
        self.tool_failures = 0
        self.last_event = "trace_started"
        self._live_logged = False
        self.sampling: Optional[Dict[str, Any]] = None
        self.phase_graph: Optional[Dict[str, Any]] = None
        self.po_json_applied: Optional[bool] = None
        self.po_num_predict_bumped = False
        self.lane_after_tool: Optional[str] = None
        self._last_checkpoint_monotonic: float = 0.0
        self.text_refusal_class: str = "none"
        self.text_refusal_snippet: str = ""
        self.patch_recovery: Optional[Dict[str, Any]] = None
        self.tool_policy_deadlock: bool = False
        self.tool_policy_deadlock_reason: str = ""
        self.resolved_edit_target: str = ""
        self.backup_switch_outcome: str = ""
        self.text_reject_content_hash: str = ""
        self.text_reject_content_hash_count: int = 0
        self.retrieval_context_sources: Optional[Dict[str, Any]] = None
        self.semantic_hits: List[Dict[str, Any]] = []
        self.memory_hits_used: List[Dict[str, Any]] = []
        self.retrieval_feedback: Optional[Dict[str, Any]] = None
        self._retrieval_memory_logged = False
        self.inference_capacity: Optional[Dict[str, Any]] = None

    def record_sprint_retrieval_context(
        self,
        *,
        context_sources: Optional[Dict[str, Any]] = None,
        semantic_hits: Optional[List[Dict[str, Any]]] = None,
        retrieval_feedback: Optional[Dict[str, Any]] = None,
    ) -> None:
        if context_sources:
            self.retrieval_context_sources = dict(context_sources)
        if semantic_hits is not None:
            self.semantic_hits = [
                {
                    "path": str(h.get("path") or ""),
                    "score": round(float(h.get("score") or 0), 4),
                    "source": str(h.get("source") or ""),
                    "denseScore": h.get("denseScore"),
                }
                for h in semantic_hits
                if isinstance(h, dict)
            ][:20]
        if retrieval_feedback is not None:
            self.retrieval_feedback = dict(retrieval_feedback)
        self._flush_checkpoint(force=False)

    def record_memory_hits_used(self, hits: List[Dict[str, Any]]) -> None:
        if self._retrieval_memory_logged:
            return
        self._retrieval_memory_logged = True
        summarized: List[Dict[str, Any]] = []
        for m in hits or []:
            if not isinstance(m, dict):
                continue
            summarized.append(
                {
                    "id": str(m.get("id") or "")[:64],
                    "category": str(m.get("category") or ""),
                    "score": round(float(m.get("score") or 0), 4),
                    "contentPreview": str(m.get("content") or "")[:200],
                }
            )
        self.memory_hits_used = summarized[:10]
        self._flush_checkpoint(force=False)

    def _note_prompt_static_dynamic_from_active_user_message(self) -> None:
        if self.prompt_tokens_static_at_first_call is not None:
            return
        try:
            from backend.services.prompt_sections import estimate_prompt_part_chars

            hint = getattr(state, "LAST_SPRINT_USER_PROMPT", "") or ""
            parts = estimate_prompt_part_chars(str(hint))
            static_chars = int(parts.get("promptCharsStatic") or 0)
            dynamic_chars = int(parts.get("promptCharsDynamic") or 0)
            if static_chars + dynamic_chars <= 0:
                return
            total_chars = static_chars + dynamic_chars
            scale = float(self.prompt_tokens_at_first_call or 0) / float(total_chars)
            self.prompt_tokens_static_at_first_call = int(static_chars * scale)
            self.prompt_tokens_dynamic_at_first_call = int(dynamic_chars * scale)
        except Exception:
            pass

    def note_resolved_edit_target(self, path: str) -> None:
        norm = str(path or "").strip().replace("\\", "/")
        if norm:
            self.resolved_edit_target = norm[:260]

    def note_backup_switch_outcome(self, outcome: str) -> None:
        text = str(outcome or "").strip()
        if text:
            self.backup_switch_outcome = text[:200]

    def note_text_reject_hash(self, content_hash: str, count: int) -> None:
        h = str(content_hash or "").strip()
        if h:
            self.text_reject_content_hash = h[:32]
        self.text_reject_content_hash_count = max(0, int(count or 0))
        if int(count or 0) >= 2:
            self.identical_text_reject_count = max(
                self.identical_text_reject_count, int(count or 0) - 1
            )

    def log_ollama_call(
        self,
        iteration: int,
        *,
        duration_ms: int,
        tool_calls: Optional[List[str]] = None,
        text_chars: int = 0,
        error: Optional[str] = None,
        error_type: Optional[str] = None,
        prompt_tokens: int = 0,
        eval_tokens: int = 0,
        total_tokens: int = 0,
        tokens_reported: bool = False,
        num_predict: Optional[int] = None,
        num_ctx: Optional[int] = None,
        done_reason: Optional[str] = None,
        prompt_eval_ms: Optional[int] = None,
        eval_ms: Optional[int] = None,
        truncated: Optional[bool] = None,
        attempt: Optional[int] = None,
        phase: Optional[str] = None,
        native_tool_calls: Optional[bool] = None,
        model_used: Optional[str] = None,
        tool_call_recovery_attempted: bool = False,
        tool_call_recovery_source: str = "",
    ) -> None:
        self.llm_iterations_used = max(self.llm_iterations_used, iteration)
        self.last_event = f"ollama:iter{iteration}"
        cap = int(num_predict) if num_predict is not None else None
        eval_n = int(eval_tokens or 0)
        if truncated is None and cap and cap > 0:
            truncated = eval_n >= max(1, cap - 2)
        elif truncated is None and done_reason:
            truncated = str(done_reason).lower() in ("length", "max_tokens")
        entry: Dict[str, Any] = {
            "iteration": iteration,
            "durationMs": duration_ms,
            "toolCalls": tool_calls or [],
            "textChars": text_chars,
            "error": error,
            "promptTokens": int(prompt_tokens or 0),
            "evalTokens": eval_n,
            "totalTokens": int(total_tokens or (prompt_tokens or 0) + eval_n),
            "tokensReported": bool(tokens_reported),
        }
        if attempt is not None:
            entry["attempt"] = int(attempt)
        if phase:
            entry["phase"] = str(phase)
        if error_type:
            entry["errorType"] = error_type
        if cap is not None:
            entry["numPredict"] = cap
        if num_ctx is not None:
            entry["numCtx"] = int(num_ctx)
        if done_reason:
            entry["doneReason"] = str(done_reason)
        if self.prompt_tokens_at_first_call is None and int(prompt_tokens or 0) > 0:
            self.prompt_tokens_at_first_call = int(prompt_tokens or 0)
            self._note_prompt_static_dynamic_from_active_user_message()
        if iteration == 1:
            try:
                from backend.services.step_invocation import mark_invocation_running

                mark_invocation_running(self.step_invocation_id or None)
            except Exception:
                pass
        if tool_calls:
            self.note_llm_call_with_tools()
            if native_tool_calls is True:
                self.note_native_tool_call()
            elif native_tool_calls is None and not any(
                str(e.get("kind") or "") == "tool_calls_recovered_from_content"
                for e in self.events[-5:]
            ):
                self.note_native_tool_call()
        if prompt_eval_ms is not None:
            entry["promptEvalMs"] = int(prompt_eval_ms)
        if eval_ms is not None:
            entry["evalMs"] = int(eval_ms)
        tps = _eval_tok_per_sec(eval_n, eval_ms)
        if tps is not None:
            entry["evalTokPerSec"] = tps
        try:
            fit = getattr(state, "LAST_NUM_CTX_FIT", None)
            if isinstance(fit, dict) and fit.get("requested"):
                entry["numCtxCeiling"] = int(fit.get("effective") or fit.get("requested") or 0) or None
        except Exception:
            pass
        if truncated is not None:
            entry["truncated"] = bool(truncated)
        if model_used:
            entry["modelUsed"] = str(model_used)
        if tool_call_recovery_attempted:
            entry["toolCallRecoveryAttempted"] = True
        source = str(tool_call_recovery_source or "").strip()
        if source:
            entry["toolCallRecoverySource"] = source[:80]
        elif tool_call_recovery_attempted:
            entry["toolCallRecoverySource"] = "none"
        self.ollama_calls.append(entry)
        self._flush_checkpoint()
        # Live rollup onto the card
        try:
            from backend.services.agent_usage import record_ollama_call_usage

            record_ollama_call_usage(
                task_id=self.task_id,
                role=self.agent,
                duration_ms=duration_ms,
                prompt_tokens=int(prompt_tokens or 0),
                eval_tokens=int(eval_tokens or 0),
                tokens_reported=bool(tokens_reported),
            )
        except Exception:
            pass

    def set_llm_iterations_max(self, max_iterations: int) -> None:
        self.llm_iterations_max = max_iterations

    def log_tool(
        self,
        name: str,
        success: bool,
        summary: str,
        *,
        duration_ms: Optional[int] = None,
        error: Optional[str] = None,
    ) -> None:
        self.tools_used.add(name)
        framework_feedback = name == "system_verify" or (
            name == "update_board" and str(summary or "").strip().startswith("Error:")
        )
        if not success and not framework_feedback:
            self.tool_failures += 1
        self.last_event = f"tool:{name}"
        limit = _TOOL_SUMMARY_FAIL if not success and name in {"apply_patch", "run_command"} else _TOOL_SUMMARY_OK
        clipped = _first_error_line(summary, limit)
        entry: Dict[str, Any] = {
            "timestamp": _now_str(),
            "toolName": name,
            "success": success,
            "summary": clipped,
        }
        if duration_ms is not None:
            entry["durationMs"] = int(duration_ms)
        if not success:
            err_line = (error or "").strip().splitlines()[0] if error else clipped
            if err_line:
                entry["error"] = err_line[:300]
            failure_class = classify_tool_failure(name, clipped)
            if failure_class:
                entry["failureClass"] = failure_class
        if name == "update_board" and success:
            lane = _lane_from_board_summary(clipped)
            if lane:
                self.lane_after_tool = lane
        self.tools_log.append(entry)
        if self.forced_tool_mode and success:
            self.note_forced_tool_mode_effective()
        self._flush_checkpoint()

    def note_forced_tool_mode_effective(self) -> None:
        self.forced_tool_mode_effective = True

    def note_native_tool_call(self) -> None:
        self.native_tool_llm_calls += 1

    def note_markdown_tool_recovery(
        self, *, native_before: bool, recovered_count: int
    ) -> None:
        if native_before:
            self.native_tool_calls_before_recovery += 1
        self.recovery_only_tool_calls += max(0, int(recovered_count or 0))

    def note_llm_call_with_tools(self) -> None:
        self.total_llm_calls_with_tools += 1

    def note_text_refusal(self, refusal_class: str, snippet: str = "") -> None:
        rc = str(refusal_class or "none").strip() or "none"
        if rc != "none":
            self.text_refusal_class = rc
            if snippet:
                self.text_refusal_snippet = str(snippet)[:120]

    def note_patch_recovery(
        self,
        *,
        pending_paths: Optional[Set[str]] = None,
        read_ok_paths: Optional[Set[str]] = None,
        write_overwrite_allowed: Optional[Set[str]] = None,
        identical_patch_blocked: bool = False,
    ) -> None:
        pending = sorted(
            {str(p).strip().replace("\\", "/") for p in (pending_paths or set()) if str(p).strip()}
        )
        read_ok = sorted(
            {str(p).strip().replace("\\", "/") for p in (read_ok_paths or set()) if str(p).strip()}
        )
        overwrite = sorted(
            {
                str(p).strip().replace("\\", "/")
                for p in (write_overwrite_allowed or set())
                if str(p).strip()
            }
        )
        self.patch_recovery = {
            "pendingPaths": pending[:24],
            "readOkPaths": read_ok[:24],
            "writeOverwriteAllowed": overwrite[:24],
            "identicalPatchBlocked": bool(identical_patch_blocked),
        }

    def note_tool_policy_deadlock(self, reason: str) -> None:
        self.tool_policy_deadlock = True
        text = str(reason or "").strip()
        if text:
            self.tool_policy_deadlock_reason = text[:200]

    def log_event(self, kind: str, message: str) -> None:
        if kind == "plan_rejected":
            self.plan_rejections += 1
        elif kind == "text_rejected":
            self.text_rejections += 1
            self.text_only_turns += 1
        elif kind == "identical_text_reject":
            self.identical_text_reject_count += 1
        elif kind == "forced_tool_mode":
            self.forced_tool_mode = True
        elif kind == "synthetic_read_fallback":
            self.note_forced_tool_mode_effective()
        elif kind == "runaway_generation_aborted":
            self.runaway_generation_aborted = True
        elif kind == "po_num_predict_bump":
            self.po_num_predict_bumped = True
        self.last_event = f"{kind}:{message[:80]}"
        self.events.append(
            {
                "timestamp": _now_str(),
                "kind": kind,
                "message": message[:500],
            }
        )
        self._flush_checkpoint()

    def _build_hint(self, exit_reason: str) -> str:
        hints = {
            "phase_cycle_cap": (
                "Card reached its durable Developer visit limit. It is latched and must be "
                "split, clarified, or explicitly reset before Dev can run again."
            ),
            "read_only_no_edits": (
                "Model read files but never called apply_patch/write_file. "
                "Text/plan responses are not tools, backlog items, or memory — model must call apply_patch. "
                "Check Model tab iteration 2+ or attach this JSON."
            ),
            "max_iterations": "Agent hit max LLM iterations without finishing edits.",
            "max_iterations_after_writes": (
                "Agent wrote files then stopped after verify was already known "
                "(duplicate skip) or hit the iteration cap."
            ),
            "identical_write_loop": (
                "The same successful patch was applied repeatedly. Stop rewriting; "
                "verify the files or split the card."
            ),
            "step_timeout": (
                "Agent step exceeded maxAgentStepDurationSec — stopped to avoid an unbounded loop. "
                "Resume with Sprint step or chat."
            ),
            "dev_step_wall": (
                "Implementer dev step hit implementerMaxDevStepWallSec — local Ollama needs a longer "
                "wall or fewer iterations per step. Raise implementer max dev step wall (sec) in "
                "Workflow settings or split the card."
            ),
            "duplicate_tool": "Same tool + identical args repeated — agent loop stop.",
            "tool_output_echo": (
                "Model repeated prior tool output in assistant text instead of calling edit tools — stopped to save GPU."
            ),
            "explore_budget_exhausted": (
                "Dev Explore budget reached without apply_patch/write_file. "
                "Split the card or narrow AC, then Run In Progress."
            ),
            "patch_budget_exhausted": (
                "Dev Patch budget reached without a successful write. "
                "Check apply_patch errors or Split the card."
            ),
            "tool_failure_stop": "Tool failures exceeded the step limit.",
            "tool_budget_exhausted": (
                "Step used its whole tool-call budget. Raise maxToolCallsPerStep or split the card."
            ),
            "ollama_fallback": "Ollama was unavailable during the step.",
            "completed_text_only": (
                "Agent returned text without write tools while still In Progress."
            ),
            "plan_exhausted": (
                "Multiple plan-only text responses were rejected; no edits written. "
                "Plan text is not executed — model must call apply_patch or write_file."
            ),
            "interrupted": "Step was cancelled or raised an exception before completing.",
            "po_clarification_incomplete": (
                "Product Owner did not apply clarification JSON or leave Needs PO. "
                "Valid JSON is applied automatically — do not restate it on the next step."
            ),
            "po_clarified": "PO clarification applied and the card left Needs PO.",
            "text_rejection_loop": (
                "Model returned apology prose instead of tools. Try backup model, manual edit "
                "on the target file, or split the card."
            ),
            "safety_refusal": (
                "Model refused with safety-style prose. Card deferred — check patch recovery / "
                "tool policy or split the task."
            ),
            "meta_refusal": (
                "Model gave up (cannot proceed) — often a tool-policy deadlock. Check patchRecovery "
                "and toolPolicyDeadlock in this trace."
            ),
        }
        return hints.get(
            exit_reason,
            "See ollamaCalls and events in this file; attach when reporting issues.",
        )

    def _build_payload(
        self,
        *,
        status: TraceStatus,
        exit_reason: Optional[str] = None,
        lane_after: Optional[str] = None,
        ok: Optional[bool] = None,
        agent_result: Optional[str] = None,
        last_step_outcome: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        now = datetime.now()
        duration_ms = int((now - self.started_monotonic).total_seconds() * 1000)
        from backend.services.build_info import diagnostics_schema_version, get_app_build_info

        payload: Dict[str, Any] = {
            "diagnosticsSchemaVersion": diagnostics_schema_version(),
            "appBuild": get_app_build_info(),
            "traceId": self.trace_id,
            "projectId": state.CURRENT_PROJECT_ID,
            "taskId": self.task_id,
            "taskTitle": self.task_title,
            "agent": self.agent,
            "status": status,
            "lastEvent": self.last_event,
            "updatedAt": now.strftime("%Y-%m-%d %H:%M:%S"),
            "startedAt": self.started_at,
            "durationMs": duration_ms,
            "laneBefore": self.lane_before,
            "toolsUsed": sorted(self.tools_used),
            "toolFailures": self.tool_failures,
            "planRejections": self.plan_rejections,
            "textRejections": self.text_rejections,
            "identicalTextRejectCount": self.identical_text_reject_count,
            "forcedToolMode": self.forced_tool_mode,
            "forcedToolModeEffective": self.forced_tool_mode_effective,
            "textOnlyTurns": self.text_only_turns,
            "promptTokensAtFirstCall": self.prompt_tokens_at_first_call,
            "promptTokensStaticAtFirstCall": self.prompt_tokens_static_at_first_call,
            "promptTokensDynamicAtFirstCall": self.prompt_tokens_dynamic_at_first_call,
            "workspaceRoot": self.workspace_root or None,
            "workspaceFingerprint": self.workspace_fingerprint or None,
            "stepInvocationId": self.step_invocation_id or None,
            "nativeToolCallRate": round(
                self.native_tool_llm_calls / max(1, len(self.ollama_calls)),
                3,
            )
            if self.ollama_calls
            else None,
            "nativeToolCallsBeforeRecovery": self.native_tool_calls_before_recovery,
            "recoveryOnlyToolCalls": self.recovery_only_tool_calls,
            "runawayGenerationAborted": self.runaway_generation_aborted,
            "llmIterations": {
                "used": self.llm_iterations_used,
                "max": self.llm_iterations_max,
            },
            "ollamaMsTotal": 0,
            "ollamaCallCount": len(self.ollama_calls),
            "promptTokensTotal": sum(int(c.get("promptTokens") or 0) for c in self.ollama_calls),
            "evalTokensTotal": sum(int(c.get("evalTokens") or 0) for c in self.ollama_calls),
            "totalTokens": sum(
                int(c.get("totalTokens") or 0)
                or (int(c.get("promptTokens") or 0) + int(c.get("evalTokens") or 0))
                for c in self.ollama_calls
            ),
            "tokensReported": any(bool(c.get("tokensReported")) for c in self.ollama_calls),
            "toolMsTotal": 0,  # filled below from toolsLog if duration present
            "ollamaCalls": self.ollama_calls,
            "toolsLog": self.tools_log,
            "events": self.events,
            "filePath": str(self.file_path),
        }
        if self.retrieval_context_sources:
            src = self.retrieval_context_sources
            payload["semanticUsed"] = bool(src.get("semanticUsed"))
            payload["semanticChunkCount"] = int(src.get("semanticChunkCount") or 0)
            payload["qdrantIndexChunks"] = int(src.get("qdrantIndexChunks") or 0)
            payload["retrievalContextSources"] = src
        if self.semantic_hits:
            payload["semanticHits"] = self.semantic_hits
        if self.memory_hits_used:
            payload["memoryHitsUsed"] = self.memory_hits_used
        if self.retrieval_feedback:
            payload["retrievalFeedback"] = self.retrieval_feedback
        if self.sampling:
            payload["sampling"] = dict(self.sampling)
        if self.inference_capacity:
            payload["inferenceCapacity"] = dict(self.inference_capacity)
        ollama_sum = sum(int(c.get("durationMs") or 0) for c in self.ollama_calls)
        # Overlapping waits / retries can sum above wall clock — never report more LLM time than the step.
        payload["ollamaMsTotal"] = min(ollama_sum, duration_ms) if duration_ms > 0 else ollama_sum
        if duration_ms > 0 and ollama_sum > duration_ms:
            payload["ollamaMsCapped"] = True
        tool_ms = 0
        for entry in self.tools_log:
            if isinstance(entry.get("durationMs"), (int, float)):
                tool_ms += int(entry["durationMs"])
        payload["toolMsTotal"] = tool_ms
        if (
            isinstance(state.LAST_STEP_PROGRESS, dict)
            and str(state.LAST_STEP_PROGRESS.get("taskId") or "") == self.task_id
            and (
                self.llm_iterations_used > 0
                or len(self.tools_log) > 0
                or len(self.ollama_calls) > 0
            )
        ):
            payload["stepProgress"] = state.LAST_STEP_PROGRESS
        payload["currentStepActivity"] = {
            "iterationsUsed": self.llm_iterations_used,
            "iterationsMax": self.llm_iterations_max,
            "toolFailures": self.tool_failures,
            "planRejections": self.plan_rejections,
            "textRejections": self.text_rejections,
            "ollamaCallCount": len(self.ollama_calls),
            "toolCallCount": len(self.tools_log),
        }
        try:
            from backend.agents.task_context import find_task_by_id

            task = find_task_by_id(self.task_id)
            if task:
                ccs: Dict[str, Any] = {
                    "devStepCount": int(task.get("devStepCount") or 0),
                    "consecutiveBadExits": int(task.get("consecutiveBadExits") or 0),
                    "phaseCycleCapReached": bool(task.get("phaseCycleCapReached")),
                    "identicalPatchFailCount": int(task.get("identicalPatchFailCount") or 0),
                    "forcePatchNextDevStep": bool(task.get("forcePatchNextDevStep")),
                }
                if task.get("devDeferredUntilStep") is not None:
                    ccs["devDeferredUntilStep"] = task.get("devDeferredUntilStep")
                if isinstance(task.get("lastRefusalDiagnosis"), dict):
                    ccs["lastRefusalDiagnosis"] = task.get("lastRefusalDiagnosis")
                graph = self.phase_graph
                if isinstance(graph, dict) and graph.get("phase"):
                    ccs["phaseGraph"] = {
                        "phase": graph.get("phase"),
                        "exploreCount": graph.get("exploreCount"),
                        "patchCount": graph.get("patchCount"),
                        "verifyCount": graph.get("verifyCount"),
                        "writeSucceeded": graph.get("writeSucceeded"),
                        "cycle": graph.get("cycle"),
                        "forcedPatch": graph.get("forcedPatch"),
                    }
                payload["cardCumulativeState"] = ccs
        except Exception:
            pass

        writes_attempted = 0
        writes_succeeded = 0
        write_paths: List[str] = []
        seen_paths: Set[str] = set()
        failure_classes: List[str] = []
        for entry in self.tools_log:
            name = str(entry.get("toolName") or "")
            if name in _WRITE_TOOLS:
                writes_attempted += 1
                if entry.get("success"):
                    writes_succeeded += 1
                    summary = str(entry.get("summary") or "").strip()
                    match = _FILE_SUMMARY_RE.match(summary)
                    path = match.group(1) if match else ""
                    if path and path != "?" and path not in seen_paths:
                        seen_paths.add(path)
                        write_paths.append(path)
            if entry.get("success") is False:
                cls = entry.get("failureClass") or classify_tool_failure(
                    name, str(entry.get("summary") or "")
                )
                if cls and cls not in failure_classes:
                    failure_classes.append(str(cls))
        payload["writesAttempted"] = writes_attempted
        payload["writesSucceeded"] = writes_succeeded
        payload["writePaths"] = write_paths[:12]
        lint_clean = bool(getattr(state, "FIX_VERIFY_LINT_CLEAN", False))
        try:
            from backend.agents.task_context import find_task_by_id as _find

            board_task = _find(self.task_id)
            if board_task is not None:
                lint_clean = lint_clean or bool(board_task.get("fixVerifyLintClean"))
        except Exception:
            pass
        payload["fixVerifyLintClean"] = lint_clean
        native_rate = (
            self.native_tool_llm_calls / max(1, len(self.ollama_calls))
            if self.ollama_calls
            else 0.0
        )
        perf = build_performance_summary(
            self,
            duration_ms=duration_ms,
            writes_succeeded=writes_succeeded,
            native_rate=native_rate,
            exit_reason=exit_reason if status == "complete" else None,
            card_state=payload.get("cardCumulativeState")
            if isinstance(payload.get("cardCumulativeState"), dict)
            else None,
        )
        payload["performanceSummary"] = perf
        ttfw = perf.get("timeToFirstWriteMs")
        payload["cursorLikenessScore"] = bool(
            writes_succeeded > 0 and native_rate >= 0.5 and duration_ms < 180_000
        )
        payload["cursorLikenessScoreV2"] = bool(
            writes_succeeded > 0
            and duration_ms < 180_000
            and (
                native_rate >= 0.5
                or (
                    bool(perf.get("markdownRecovery"))
                    and ttfw is not None
                    and int(ttfw) < 45_000
                )
            )
        )
        if failure_classes:
            payload["toolFailureClasses"] = failure_classes
        if self.text_refusal_class and self.text_refusal_class != "none":
            payload["textRefusalClass"] = self.text_refusal_class
            if self.text_refusal_snippet:
                payload["textRefusalSnippet"] = self.text_refusal_snippet
        if self.resolved_edit_target:
            payload["resolvedEditTarget"] = self.resolved_edit_target
        if self.backup_switch_outcome:
            payload["backupSwitchOutcome"] = self.backup_switch_outcome
        if self.text_reject_content_hash:
            payload["textRejectContentHash"] = self.text_reject_content_hash
            if self.text_reject_content_hash_count:
                payload["textRejectContentHashCount"] = self.text_reject_content_hash_count
        if self.patch_recovery:
            payload["patchRecovery"] = dict(self.patch_recovery)
        if self.tool_policy_deadlock:
            payload["toolPolicyDeadlock"] = True
            if self.tool_policy_deadlock_reason:
                payload["toolPolicyDeadlockReason"] = self.tool_policy_deadlock_reason
        if self.agent == "Product Owner":
            payload["poJsonApplied"] = bool(self.po_json_applied)
            payload["poNumPredictBumped"] = bool(self.po_num_predict_bumped)
            if self.lane_after_tool:
                payload["laneAfterTool"] = self.lane_after_tool

        if status == "complete":
            payload.update(
                {
                    "endedAt": now.strftime("%Y-%m-%d %H:%M:%S"),
                    "exitReason": exit_reason,
                    "laneAfter": lane_after,
                    "ok": ok,
                    "agentResultSnippet": (agent_result or "")[:500],
                    "lastStepOutcome": last_step_outcome,
                    "hint": self._build_hint(exit_reason or ""),
                }
            )
            if isinstance(last_step_outcome, dict):
                if last_step_outcome.get("parkAttempted"):
                    payload["parkAttempted"] = True
                    payload["parkSucceeded"] = bool(last_step_outcome.get("parkSucceeded"))
                block = str(last_step_outcome.get("parkBlockReason") or "").strip()
                if block:
                    payload["parkBlockReason"] = block
                kind = str(last_step_outcome.get("needsUserKind") or "").strip()
                if kind:
                    payload["needsUserKind"] = kind
            try:
                from backend.services.dev_autonomy import autonomy_snapshot

                payload["devAutonomy"] = autonomy_snapshot()
            except Exception:
                pass
            try:
                from backend.services.step_file_snapshot import compute_files_changed_since_step_start

                payload.update(compute_files_changed_since_step_start())
            except Exception:
                pass
        return payload

    def _flush_checkpoint(self, *, force: bool = False) -> None:
        import time

        from backend import state as _state

        if not force and getattr(_state, "ACTIVE_SPRINT_TASK_ID", None):
            from backend.services.persistence_flush import mark_dirty

            mark_dirty("step_checkpoint")
            return
        now = time.monotonic()
        if not force and self._last_checkpoint_monotonic and (now - self._last_checkpoint_monotonic) < 60:
            if str(self.last_event or "").startswith("ollama_wait"):
                return
        self._last_checkpoint_monotonic = now
        payload = self._build_payload(status="running")
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.file_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        if not self._live_logged:
            self._live_logged = True
            add_system_log(
                "System",
                "info",
                f"Step diagnostics (live): {self.file_path}",
            )

    def finalize(
        self,
        *,
        exit_reason: str,
        lane_after: str,
        ok: bool,
        agent_result: Optional[str] = None,
        last_step_outcome: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        payload = self._build_payload(
            status="complete",
            exit_reason=exit_reason,
            lane_after=lane_after,
            ok=ok,
            agent_result=agent_result,
            last_step_outcome=last_step_outcome,
        )
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.file_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        try:
            from backend.services.agent_usage import record_step_usage_from_trace

            record_step_usage_from_trace(self)
        except Exception:
            pass
        _prune_old_files(self.file_path.parent)
        duration_ms = payload["durationMs"]
        tools_summary = ",".join(sorted(self.tools_used)) or "none"
        add_system_log(
            "System",
            "info",
            f"Step diagnostics: {self.file_path} (exit={exit_reason}, tools={tools_summary}, {duration_ms // 1000}s)",
        )
        return payload


def _prune_old_files(project_dir: Path) -> None:
    files = sorted(project_dir.glob("step-*.json"), key=lambda p: p.stat().st_mtime)
    while len(files) > MAX_FILES_PER_PROJECT:
        oldest = files.pop(0)
        try:
            oldest.unlink()
        except OSError:
            pass


def get_active_trace() -> Optional[StepDiagnosticsTracker]:
    return state.ACTIVE_STEP_DIAGNOSTICS


def flush_step_checkpoint_sync() -> None:
    trace = get_active_trace()
    if trace is not None:
        trace._flush_checkpoint(force=True)


def get_active_trace_summary() -> Optional[Dict[str, Any]]:
    trace = get_active_trace()
    if not trace:
        return None
    return {
        "traceId": trace.trace_id,
        "filePath": str(trace.file_path),
        "status": "running",
        "taskId": trace.task_id,
        "taskTitle": trace.task_title,
        "lastEvent": trace.last_event,
        "updatedAt": _now_str(),
    }


def start_step_trace(
    task_id: str,
    task_title: str,
    agent: str,
    lane: str,
) -> StepDiagnosticsTracker:
    # Agent result is step-local; never let a prior card's stop text determine this exit.
    state.LAST_AGENT_STEP_RESULT = None
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    slug = _safe_task_slug(task_id)
    project_dir = diagnostics_dir(state.CURRENT_PROJECT_ID)
    file_path = project_dir / f"step-{slug}-{stamp}.json"
    tracker = StepDiagnosticsTracker(
        task_id=task_id,
        task_title=task_title,
        agent=agent,
        lane_before=lane,
        file_path=file_path,
    )
    tracker.inference_capacity = capture_inference_capacity_snapshot()
    try:
        from backend.services.workspace_fingerprint import stamp_active_workspace

        root, fp = stamp_active_workspace()
        tracker.workspace_root = root
        tracker.workspace_fingerprint = fp
    except Exception:
        pass
    try:
        from backend.services.step_invocation import accept_step_invocation

        inv = accept_step_invocation(
            trace_id=tracker.trace_id,
            task_id=task_id,
            agent=agent,
            diagnostics_file=str(file_path),
            workspace_fingerprint=tracker.workspace_fingerprint,
            workspace_root=tracker.workspace_root,
        )
        tracker.step_invocation_id = inv.invocation_id
    except Exception:
        pass
    state.ACTIVE_STEP_DIAGNOSTICS = tracker
    add_system_log(
        "System",
        "info",
        f"Step diagnostics trace {tracker.trace_id} started — {file_path}",
    )
    tracker._flush_checkpoint()
    from backend.services.sprint_session import touch_session

    touch_session(
        last_event="trace_started",
        diagnostics_file=str(tracker.file_path),
        force=True,
    )
    try:
        from backend.services.harness_events import emit_session_start

        emit_session_start(
            trace_id=tracker.trace_id,
            task_id=task_id,
            agent=agent,
            lane=lane,
            diagnostics_file=str(file_path),
            workspace_fingerprint=tracker.workspace_fingerprint,
        )
    except Exception:
        pass
    return tracker


def finalize_orphaned_diagnostics(
    *,
    task_id: str,
    diagnostics_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Finalize a diagnostics JSON file left in running state after app restart."""
    project_dir = diagnostics_dir(state.CURRENT_PROJECT_ID)
    target_path: Optional[Path] = None

    if diagnostics_path:
        candidate = Path(diagnostics_path)
        if candidate.is_file():
            target_path = candidate

    if target_path is None and task_id:
        matches: List[tuple[float, Path, Dict[str, Any]]] = []
        for file_path in project_dir.glob("step-*.json"):
            try:
                data = json.loads(file_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            if data.get("status") == "running" and data.get("taskId") == task_id:
                matches.append((file_path.stat().st_mtime, file_path, data))
        if matches:
            matches.sort(key=lambda item: item[0], reverse=True)
            target_path = matches[0][1]

    if target_path is None:
        return None

    try:
        data = json.loads(target_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None

    if data.get("status") != "running":
        return {
            "filePath": str(target_path),
            "lastEvent": data.get("lastEvent", ""),
        }

    now = datetime.now()
    duration_ms = int(data.get("durationMs", 0))
    started_at = data.get("startedAt")
    if isinstance(started_at, str):
        try:
            started = datetime.strptime(started_at, "%Y-%m-%d %H:%M:%S")
            duration_ms = int((now - started).total_seconds() * 1000)
        except ValueError:
            pass

    data.update(
        {
            "status": "complete",
            "exitReason": "interrupted",
            "endedAt": now.strftime("%Y-%m-%d %H:%M:%S"),
            "updatedAt": now.strftime("%Y-%m-%d %H:%M:%S"),
            "ok": False,
            "laneAfter": data.get("laneBefore"),
            "hint": "App restarted during this step",
            "durationMs": duration_ms,
        }
    )
    with open(target_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)

    return {
        "filePath": str(target_path),
        "lastEvent": data.get("lastEvent", ""),
    }


def log_ollama_call(
    iteration: int,
    *,
    duration_ms: int,
    tool_calls: Optional[List[str]] = None,
    text_chars: int = 0,
    error: Optional[str] = None,
    error_type: Optional[str] = None,
    prompt_tokens: int = 0,
    eval_tokens: int = 0,
    total_tokens: int = 0,
    tokens_reported: bool = False,
    num_predict: Optional[int] = None,
    num_ctx: Optional[int] = None,
    done_reason: Optional[str] = None,
    prompt_eval_ms: Optional[int] = None,
    eval_ms: Optional[int] = None,
    truncated: Optional[bool] = None,
    attempt: Optional[int] = None,
    phase: Optional[str] = None,
    native_tool_calls: Optional[bool] = None,
    model_used: Optional[str] = None,
    tool_call_recovery_attempted: bool = False,
    tool_call_recovery_source: str = "",
) -> None:
    trace = get_active_trace()
    if trace:
        trace.log_ollama_call(
            iteration,
            duration_ms=duration_ms,
            tool_calls=tool_calls,
            text_chars=text_chars,
            error=error,
            error_type=error_type,
            prompt_tokens=prompt_tokens,
            eval_tokens=eval_tokens,
            total_tokens=total_tokens,
            tokens_reported=tokens_reported,
            num_predict=num_predict,
            num_ctx=num_ctx,
            done_reason=done_reason,
            prompt_eval_ms=prompt_eval_ms,
            eval_ms=eval_ms,
            truncated=truncated,
            attempt=attempt,
            phase=phase,
            native_tool_calls=native_tool_calls,
            model_used=model_used,
            tool_call_recovery_attempted=tool_call_recovery_attempted,
            tool_call_recovery_source=tool_call_recovery_source,
        )
        from backend.services.sprint_session import touch_session

        touch_session(
            last_event=f"ollama:iter{iteration}",
            diagnostics_file=str(trace.file_path),
        )
        done_l = str(done_reason or "").lower()
        if done_l in ("length", "max_tokens"):
            log_event(
                "ctx_truncated",
                f"doneReason={done_reason} num_ctx={num_ctx} eval_count={eval_tokens}",
            )
        if error_type == "empty_generation_timeout":
            log_event(
                "empty_generation_timeout",
                f"elapsed_ms={duration_ms} eval_count={eval_tokens}",
            )


def log_tool(
    name: str,
    success: bool,
    summary: str,
    *,
    duration_ms: Optional[int] = None,
    error: Optional[str] = None,
) -> None:
    trace = get_active_trace()
    if trace:
        trace.log_tool(name, success, summary, duration_ms=duration_ms, error=error)
        from backend.services.sprint_session import touch_session

        touch_session(
            last_event=f"tool:{name}",
            diagnostics_file=str(trace.file_path),
        )


def format_ollama_wait_event(
    *,
    iteration: int,
    max_iterations: int,
    model: str = "",
    elapsed_sec: int = 0,
    last_tool: Optional[str] = None,
) -> str:
    """lastEvent / diagnostics line while an Ollama call is in flight."""
    msg = (
        f"iter {int(iteration)}/{int(max_iterations)} "
        f"elapsed={int(elapsed_sec)}s model={str(model or '?')}"
    )
    tool = str(last_tool or "").strip()
    if tool:
        msg += f" last_tool={tool}"
    return msg


def format_console_ollama_wait(
    *,
    elapsed_sec: int,
    iteration: int,
    max_iterations: int,
    last_tool: Optional[str] = None,
) -> str:
    """Console line while an Ollama call is in flight (user-visible system log)."""
    msg = (
        f"Still waiting for Ollama — {int(elapsed_sec)}s, "
        f"iter {int(iteration)}/{int(max_iterations)}"
    )
    tool = str(last_tool or "").strip()
    if tool:
        msg += f", last_tool={tool}"
    return msg


def last_tool_name_from_active_trace() -> str:
    trace = get_active_trace()
    log = getattr(trace, "tools_log", None) or []
    if not log:
        return ""
    return str((log[-1] or {}).get("toolName") or "").strip()


def log_event(kind: str, message: str) -> None:
    trace = get_active_trace()
    if trace:
        trace.log_event(kind, message)
        from backend.services.sprint_session import touch_session

        touch_session(
            last_event=f"{kind}:{message[:80]}",
            diagnostics_file=str(trace.file_path),
        )


def set_llm_iterations_max(max_iterations: int) -> None:
    trace = get_active_trace()
    if trace:
        trace.set_llm_iterations_max(max_iterations)


def record_sampling_snapshot(sampling: Dict[str, Any]) -> None:
    trace = get_active_trace()
    if trace and sampling:
        snap = {k: v for k, v in sampling.items() if v is not None}
        if snap:
            trace.sampling = snap
            trace._flush_checkpoint()


def record_phase_graph(snapshot: Optional[Dict[str, Any]]) -> None:
    trace = get_active_trace()
    if trace and isinstance(snapshot, dict) and snapshot.get("phase"):
        trace.phase_graph = snapshot
        trace._flush_checkpoint()


def record_po_json_applied(applied: bool) -> None:
    trace = get_active_trace()
    if trace:
        trace.po_json_applied = bool(applied)
        trace._flush_checkpoint()


def gates_remaining_for_lane(lane: Optional[str]) -> List[str]:
    """Lanes still ahead before Done (honest pipeline remaining)."""
    from backend.services.workflow_settings import get_workflow_settings

    settings = get_workflow_settings()
    order = ["In Progress"]
    if settings.get("requireCodeReview"):
        order.append("Code Review")
    order.extend(["QA", "Done"])
    current = (lane or "").strip()
    if current == "Done":
        return []
    if current not in order:
        # Needs PO / Needs User / Backlog etc. — full remaining implementation gates
        return [g for g in order if g != "In Progress"]
    idx = order.index(current)
    return order[idx + 1 :]


def files_written_this_step(tools_log: Optional[List[Dict[str, Any]]] = None) -> List[str]:
    """Paths written via write_file / apply_patch in this step's tools_log."""
    trace = get_active_trace()
    entries = tools_log if tools_log is not None else (trace.tools_log if trace else [])
    paths: List[str] = []
    seen: set[str] = set()
    for entry in entries:
        name = str(entry.get("toolName") or "")
        if name not in _WRITE_TOOLS:
            continue
        if entry.get("success") is False:
            continue
        summary = str(entry.get("summary") or "").strip()
        match = _FILE_SUMMARY_RE.match(summary)
        path = match.group(1) if match else ""
        if path and path != "?" and path not in seen:
            seen.add(path)
            paths.append(path)
    return paths[:12]


def build_card_work_snapshot(
    task: Optional[Dict[str, Any]] = None,
    *,
    task_id: Optional[str] = None,
    lane: Optional[str] = None,
    files_this_step: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Honest card-level remaining-work signals (no invented AC %)."""
    from backend.agents.task_context import find_task_by_id, get_task_lane, is_task_done, normalize_task

    if task is None and task_id:
        task = find_task_by_id(str(task_id))
    if task:
        normalize_task(task)
        task_id = str(task.get("id") or task_id or "")
    else:
        task = {}

    resolved_lane = lane or (get_task_lane(task_id) if task_id else None) or str(task.get("status") or "")
    subtask_ids = [str(s) for s in (task.get("subtaskIds") or [])]
    subtasks_done = sum(1 for sid in subtask_ids if is_task_done(sid))
    ac = task.get("acceptanceCriteria") or []
    ac_count = len(ac) if isinstance(ac, list) else 0
    stuck = int(task.get("stuckLoops") or 0)
    dev_steps = int(task.get("devStepCount") or 0)
    files = files_this_step if files_this_step is not None else files_written_this_step()

    work_items: List[Dict[str, Any]] = []
    if task:
        try:
            from backend.services.agent_work_items import refresh_agent_work_items

            work_items = refresh_agent_work_items(task)
        except Exception:
            raw = task.get("agentWorkItems") or []
            work_items = [x for x in raw if isinstance(x, dict)][:12]

    return {
        "subtasksDone": subtasks_done,
        "subtasksTotal": len(subtask_ids),
        "stepsOnCard": dev_steps,
        "stuckLoops": stuck,
        "poRoundTrips": int(task.get("poRoundTrips") or 0),
        "gatesRemaining": gates_remaining_for_lane(resolved_lane),
        "filesThisStep": files,
        "acCount": ac_count,
        "lane": resolved_lane,
        "agentWorkItems": work_items,
    }


def build_live_intent(
    *,
    phase: str,
    iteration: int = 0,
    max_iterations: int = 0,
    tool_name: Optional[str] = None,
    tool_summary: Optional[str] = None,
    reject_label: Optional[str] = None,
    elapsed_sec: Optional[int] = None,
    model: Optional[str] = None,
) -> str:
    """One-line what-the-agent-is-doing-now for UI."""
    iter_bit = f" — iter {iteration}/{max_iterations}" if max_iterations else ""
    if phase == "awaiting_ollama":
        model_bit = f" ({model})" if model else ""
        elapsed_bit = f" · {elapsed_sec}s" if elapsed_sec is not None and elapsed_sec > 0 else ""
        return (
            f"Waiting for model (Ollama){model_bit}{iter_bit}{elapsed_bit} "
            "— LLM call in flight, no tool running"
        )[:220]
    if phase == "thinking":
        if max_iterations:
            return f"Thinking (iter {iteration}/{max_iterations})"
        return "Thinking"
    if phase in ("plan_reject", "text_reject") or reject_label:
        label = reject_label or ("plan-only" if phase == "plan_reject" else "text-only")
        return f"Retrying after {label} — need apply_patch{iter_bit}"
    if phase == "tool" or tool_name:
        name = tool_name or "tool"
        detail = (tool_summary or "").strip()
        if detail and not detail.startswith(name):
            return f"Running {name}: {detail[:200]}"
        if detail:
            return f"Running {detail[:200]}"
        return f"Running {name}{iter_bit}"
    if phase == "completed":
        return "Step completed"
    if phase == "failed":
        return "Step failed"
    return (phase or "Working")[:160]


def build_step_progress(
    *,
    task_id: Optional[str],
    iterations_used: int,
    iterations_max: int,
    tools_used: Optional[Set[str]] = None,
    failed_tool_keys: Optional[List[Any]] = None,
    stuck_loop: bool = False,
    intent: Optional[str] = None,
    why_card_stayed: Optional[str] = None,
    suggested_action: Optional[str] = None,
    card_progress: Optional[Dict[str, Any]] = None,
    dev_phase_graph: Optional[Dict[str, Any]] = None,
    model_switches: int = 0,
) -> Dict[str, Any]:
    """Snapshot of what the agent did — used for max-iter Extend UX + card observability."""
    trace = get_active_trace()
    tools_ordered: List[str] = []
    last_tools: List[Dict[str, Any]] = []
    plan_rej = 0
    text_rej = 0
    duration_ms: Optional[int] = None
    last_tool_summary = ""

    if trace:
        plan_rej = trace.plan_rejections
        text_rej = trace.text_rejections
        duration_ms = int((datetime.now() - trace.started_monotonic).total_seconds() * 1000)
        for entry in trace.tools_log:
            name = str(entry.get("toolName") or "")
            if name and name not in tools_ordered:
                tools_ordered.append(name)
        last_tools = [
            {
                "toolName": e.get("toolName"),
                "success": e.get("success"),
                "summary": str(e.get("summary") or "")[:120],
            }
            for e in trace.tools_log[-5:]
        ]
        if trace.tools_log:
            last = trace.tools_log[-1]
            last_tool_summary = (
                f"{last.get('toolName')}: {str(last.get('summary') or '')[:160]}"
            )
        # Detect repeated same-args failures from tools_log names if keys not passed
        if not stuck_loop and failed_tool_keys:
            from collections import Counter

            counts = Counter(failed_tool_keys)
            stuck_loop = any(c >= 2 for c in counts.values())
        elif not stuck_loop and len(trace.tools_log) >= 3:
            recent = [e.get("toolName") for e in trace.tools_log[-3:] if e.get("success") is False]
            if len(recent) >= 3 and len(set(recent)) == 1:
                stuck_loop = True

    if tools_used:
        for name in sorted(tools_used):
            if name not in tools_ordered:
                tools_ordered.append(name)

    files_this_step = files_written_this_step()
    resolved_task_id = task_id or (trace.task_id if trace else None)
    snapshot = card_progress or build_card_work_snapshot(
        task_id=str(resolved_task_id) if resolved_task_id else None,
        files_this_step=files_this_step,
    )

    if not intent and last_tool_summary:
        intent = build_live_intent(phase="tool", tool_summary=last_tool_summary)
    elif not intent:
        intent = build_live_intent(
            phase="thinking",
            iteration=iterations_used,
            max_iterations=iterations_max,
        )

    phase_snap = dev_phase_graph
    if phase_snap is None:
        run = getattr(state, "ACTIVE_AGENT_RUN", None)
        if run is not None and getattr(run, "dev_phase_graph", None):
            phase_snap = dict(run.dev_phase_graph)

    llm_calls = len(trace.ollama_calls) if trace else int(iterations_used or 0)
    tool_calls = len(trace.tools_log) if trace else len(tools_ordered)
    failed_tools = int(trace.tool_failures) if trace else 0
    prompt_chars_approx = 0
    if trace and trace.ollama_calls:
        for call in trace.ollama_calls:
            prompt_chars_approx += int(call.get("textChars") or 0)
            # Prefer token-based estimate when available (~4 chars/token)
            pt = int(call.get("promptTokens") or 0)
            if pt:
                prompt_chars_approx = max(prompt_chars_approx, pt * 4)
    progress: Dict[str, Any] = {
        "taskId": resolved_task_id,
        "iterationsUsed": iterations_used,
        "iterationsMax": iterations_max,
        "toolsUsed": tools_ordered,
        "lastTools": last_tools,
        "planRejections": plan_rej,
        "textRejections": text_rej,
        "lastToolSummary": last_tool_summary,
        "stuckLoop": stuck_loop,
        "intent": intent,
        "cardProgress": snapshot,
        "filesThisStep": files_this_step,
        "llmCalls": llm_calls,
        "toolCalls": tool_calls,
        "failedTools": failed_tools,
        "promptCharsApprox": prompt_chars_approx,
        "modelSwitches": int(model_switches or 0),
    }
    if duration_ms is not None:
        progress["durationMs"] = duration_ms
    if why_card_stayed:
        progress["whyCardStayed"] = why_card_stayed
    if suggested_action:
        progress["suggestedAction"] = suggested_action
    if phase_snap:
        progress["devPhaseGraph"] = phase_snap
        if phase_snap.get("label"):
            progress["devPhase"] = phase_snap.get("label")
    return progress


def store_step_progress(progress: Dict[str, Any]) -> None:
    state.LAST_STEP_PROGRESS = progress
    task_id = progress.get("taskId")
    if not task_id:
        return
    from backend.agents.task_context import find_task_by_id, normalize_task

    task = find_task_by_id(str(task_id))
    if task:
        normalize_task(task)
        task["lastStepProgress"] = progress


def _phase_graph_richness(snap: Optional[Dict[str, Any]]) -> tuple:
    """Sort key: prefer higher cycle, longer history, then terminal progress."""
    if not snap or not isinstance(snap, dict):
        return (0, 0, 0, 0)
    hist = snap.get("cycleHistory") or snap.get("cycle_history") or []
    hist_len = len(hist) if isinstance(hist, list) else 0
    cycle = int(snap.get("cycle") or 0)
    phase = str(snap.get("phase") or "").lower()
    phase_rank = {"done": 4, "stuck": 3, "verify": 2, "patch": 1, "explore": 0}.get(phase, 0)
    tools = (
        int(snap.get("exploreCount") or snap.get("explore_count") or 0)
        + int(snap.get("patchCount") or snap.get("patch_count") or 0)
        + int(snap.get("verifyCount") or snap.get("verify_count") or 0)
    )
    return (cycle, hist_len, phase_rank, tools)


def prefer_richer_phase_graph(
    incoming: Optional[Dict[str, Any]],
    existing: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Keep the graph with more cycle/history signal; never replace richer with poorer."""
    if incoming and not existing:
        return dict(incoming)
    if existing and not incoming:
        return dict(existing)
    if not incoming and not existing:
        return None
    if _phase_graph_richness(incoming) >= _phase_graph_richness(existing):
        return dict(incoming)  # type: ignore[arg-type]
    return dict(existing)  # type: ignore[arg-type]


def persist_step_progress_from_active_run(
    *,
    dev_phase_graph: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Merge current agent-run phase graph into task.lastStepProgress before finish_run clears the run.
    Prefer richer graphs so stale Cycle 1 blobs cannot wipe Cycle 2 history.
    """
    run = getattr(state, "ACTIVE_AGENT_RUN", None)
    task_id = getattr(run, "task_id", None) if run is not None else None
    phase_snap = dev_phase_graph
    if phase_snap is None and run is not None:
        raw = getattr(run, "dev_phase_graph", None)
        if isinstance(raw, dict) and raw.get("phase"):
            phase_snap = dict(raw)

    existing: Optional[Dict[str, Any]] = None
    if isinstance(getattr(state, "LAST_STEP_PROGRESS", None), dict):
        global_progress = state.LAST_STEP_PROGRESS
        if not task_id or str(global_progress.get("taskId") or "") == str(task_id):
            existing = global_progress
    if task_id:
        from backend.agents.task_context import find_task_by_id, normalize_task

        task = find_task_by_id(str(task_id))
        if task:
            normalize_task(task)
            lsp = task.get("lastStepProgress")
            if isinstance(lsp, dict):
                existing = lsp if existing is None else existing

    existing_graph = None
    if isinstance(existing, dict):
        eg = existing.get("devPhaseGraph") or existing.get("dev_phase_graph")
        if isinstance(eg, dict) and eg.get("phase"):
            existing_graph = eg

    chosen = prefer_richer_phase_graph(phase_snap, existing_graph)
    if chosen is None and existing is None:
        return None

    # Start from same-task progress only. Current-step counters never inherit prior runs.
    base = dict(existing) if isinstance(existing, dict) else {}
    iterations_used = 0
    iterations_max = 0
    if run is not None:
        iterations_used = int(getattr(run, "iteration", 0) or 0)
        iterations_max = int(getattr(run, "max_iterations", 0) or 0)
        task_id = task_id or getattr(run, "task_id", None)

    progress = build_step_progress(
        task_id=str(task_id) if task_id else None,
        iterations_used=iterations_used,
        iterations_max=iterations_max,
        tools_used=set(base.get("toolsUsed") or base.get("tools_used") or []) or None,
        stuck_loop=bool(base.get("stuckLoop") or base.get("stuck_loop")),
        intent=base.get("intent") or (getattr(run, "intent", None) if run else None),
        why_card_stayed=base.get("whyCardStayed") or base.get("why_card_stayed"),
        suggested_action=base.get("suggestedAction") or base.get("suggested_action"),
        card_progress=base.get("cardProgress") or base.get("card_progress"),
        dev_phase_graph=chosen,
    )
    # Preserve richer graph even if build_step_progress pulled a poorer run snap
    if chosen:
        progress["devPhaseGraph"] = chosen
        if chosen.get("label"):
            progress["devPhase"] = chosen.get("label")
    store_step_progress(progress)
    return progress


def derive_exit_reason(
    *,
    agent_result: Optional[str],
    tools_used: Optional[Set[str]],
    lane_before: str,
    lane_after: str,
) -> str:
    tools = tools_used or set()
    if state.DEV_STEP_INTERRUPTED or state.SPRINT_CANCEL:
        return "interrupted"
    if agent_result == "SIMULATION_FALLBACK":
        return "ollama_fallback"
    if agent_result and str(agent_result).startswith("LLM_CALL_FAILED"):
        lower = str(agent_result).lower()
        if "empty generation" in lower:
            return "empty_generation_timeout"
        return "llm_call_failed"
    if agent_result and agent_result.startswith("Timed out:"):
        if getattr(state, "DEV_STEP_INTRASTEP_WALL", False):
            return "dev_step_wall"
        return "step_timeout"
    if agent_result and _is_lint_recovery_message(agent_result):
        return "lint_stay_in_progress"
    if agent_result and _is_dev_precheck_skip_message(agent_result):
        return "dev_precheck_skip"
    if getattr(state, "DEV_STEP_INTRASTEP_WALL", False):
        return "dev_step_wall"
    if agent_result and agent_result.startswith("Stopped:"):
        lower = agent_result.lower()
        if "safety refusal" in lower:
            return "safety_refusal"
        if "meta refusal" in lower:
            return "meta_refusal"
        if "deferred to pick another card" in lower and "meta refusal" in lower:
            return "meta_refusal"
        if "tool-policy churn" in lower:
            return "meta_refusal"
        if "text rejection loop" in lower:
            return "text_rejection_loop"
        if "phase cycle cap" in lower or "developer visit budget" in lower:
            return "phase_cycle_cap"
        if "generation truncated" in lower:
            return "po_generation_truncated"
        if "clarification incomplete" in lower:
            return "po_clarification_incomplete"
        if "identical arguments" in lower or "same arguments" in lower:
            return "duplicate_tool"
        if "explore tool budget" in lower:
            trace = get_active_trace()
            if trace and trace.tools_log:
                patch_attempted = any(
                    str(e.get("toolName") or "") == "apply_patch" for e in trace.tools_log
                )
                writes_attempted = sum(
                    1
                    for e in trace.tools_log
                    if str(e.get("toolName") or "") in _WRITE_TOOLS
                )
                if patch_attempted or writes_attempted > 0:
                    return "tool_failure_stop"
            return "explore_budget_exhausted"
        if "patch tool budget" in lower:
            return "patch_budget_exhausted"
        if "repeated tool output" in lower or "tool output echo" in lower:
            return "tool_output_echo"
        if "identical apply_patch" in lower or "same apply_patch" in lower:
            return "tool_failure_stop"
        if "identical write loop" in lower:
            return "identical_write_loop"
        if "files already written this step" in lower or "lint_after_write" in lower:
            return "max_iterations_after_writes"
        if "task already done" in lower:
            trace_early = get_active_trace()
            step_wrote = bool(tools & _WRITE_TOOLS) or bool(
                trace_early and _write_tools_succeeded(trace_early.tools_log)
            )
            if step_wrote:
                return "completed_with_writes"
            return "lane_advanced"
        return "tool_failure_stop"
    wrote = False
    trace = get_active_trace()
    if trace:
        wrote = _write_tools_succeeded(trace.tools_log)
    if agent_result and agent_result.startswith("Max tool iterations"):
        if wrote:
            return "max_iterations_after_writes"
        return "max_iterations"
    if state.DEV_STEP_READ_ONLY_NO_EDITS:
        return "read_only_no_edits"
    if state.DEV_STEP_COMMAND_REPEAT_NO_PROGRESS:
        return "command_repeat_no_progress"
    if trace and trace.plan_rejections >= 2 and not wrote:
        return "plan_exhausted"
    if trace and _apply_patch_failed_after_write(trace.tools_log):
        try:
            from backend.agents.task_context import find_task_by_id
            from backend.services.needs_user_guard import stuck_is_tool_or_lint

            task = find_task_by_id(trace.task_id)
            if task and stuck_is_tool_or_lint(task):
                return "tool_failure_stop"
        except Exception:
            pass
    if wrote or (not trace and tools & _WRITE_TOOLS):
        return "completed_with_writes"
    if lane_before == "Needs PO":
        if lane_after != "Needs PO":
            return "po_clarified"
        return "po_clarification_incomplete"
    if lane_before == lane_after == "In Progress" and agent_result:
        if trace and str(getattr(trace, "agent", "") or "") == "System":
            if _is_lint_recovery_message(agent_result):
                return "lint_stay_in_progress"
            return "lint_stay_in_progress"
        return "completed_text_only"
    if lane_before != lane_after:
        return "lane_advanced"
    return "completed_text_only"


def finalize_active_step_trace(
    *,
    lane_after: str,
    agent_result: Optional[str] = None,
    tools_used: Optional[Set[str]] = None,
) -> Optional[Dict[str, Any]]:
    trace = get_active_trace()
    if not trace:
        return None
    outcome = state.LAST_STEP_OUTCOME if isinstance(state.LAST_STEP_OUTCOME, dict) else None
    ok = bool(outcome.get("ok")) if outcome else True
    if state.DEV_STEP_INTERRUPTED or state.SPRINT_CANCEL:
        ok = False
        if not outcome or str(outcome.get("exitReason") or "") != "interrupted":
            outcome = None
    exit_reason = derive_exit_reason(
        agent_result=agent_result or state.LAST_AGENT_STEP_RESULT,
        tools_used=tools_used or trace.tools_used,
        lane_before=trace.lane_before,
        lane_after=lane_after,
    )
    summary = trace.finalize(
        exit_reason=exit_reason,
        lane_after=lane_after,
        ok=ok,
        agent_result=agent_result or state.LAST_AGENT_STEP_RESULT,
        last_step_outcome=outcome,
    )
    try:
        from backend.services.step_invocation import mark_invocation_terminal

        mark_invocation_terminal(
            f"{exit_reason}:{'ok' if ok else 'fail'}",
            invocation_id=trace.step_invocation_id or None,
        )
    except Exception:
        pass
    state.LAST_STEP_DIAGNOSTICS = summary
    state.ACTIVE_STEP_DIAGNOSTICS = None
    try:
        from backend.services.harness_events import emit_session_end, emit_step_exit

        emit_session_end(
            trace_id=str(summary.get("traceId") or ""),
            task_id=str(summary.get("taskId") or ""),
            exit_reason=str(summary.get("exitReason") or exit_reason),
            ok=bool(summary.get("ok")),
            duration_ms=int(summary.get("durationMs") or 0),
        )
        emit_step_exit(
            trace_id=str(summary.get("traceId") or ""),
            task_id=str(summary.get("taskId") or ""),
            exit_reason=str(summary.get("exitReason") or exit_reason),
            ok=bool(summary.get("ok")),
        )
    except Exception:
        pass
    return summary


def clear_active_step_trace() -> None:
    state.ACTIVE_STEP_DIAGNOSTICS = None
