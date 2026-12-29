"""NDJSON harness event stream (CLI/CI) mirrored to SSE as harness_event."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from backend import state
from backend.config import diagnostics_dir
from backend.services.events import publish_event
from backend.services.workflow_settings import get_workflow_settings

_HARNESS_VERSION = 1
_write_lock = threading.Lock()


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _stream_path() -> Optional[Path]:
    ws = get_workflow_settings()
    if ws.get("enableHarnessEventStream") is False:
        return None
    raw = str(ws.get("harnessEventStreamPath") or "").strip()
    if raw:
        return Path(raw)
    project = str(state.CURRENT_PROJECT_ID or "default-proj")
    return diagnostics_dir(project) / "harness-events.ndjson"


def _invocation_id() -> Optional[str]:
    try:
        from backend.services.step_diagnostics import get_active_trace

        trace = get_active_trace()
        if trace is not None:
            inv = getattr(trace, "step_invocation_id", None)
            if inv:
                return str(inv)
    except Exception:
        pass
    return None


def emit_harness_event(event: str, **fields: Any) -> None:
    """Append one NDJSON line and publish SSE harness_event (best-effort)."""
    payload: Dict[str, Any] = {
        "v": _HARNESS_VERSION,
        "ts": _now_iso(),
        "event": event,
    }
    inv = _invocation_id()
    if inv and "stepInvocationId" not in fields:
        payload["stepInvocationId"] = inv
    tid = fields.get("taskId")
    if not tid and state.ACTIVE_SPRINT_TASK_ID:
        payload.setdefault("taskId", state.ACTIVE_SPRINT_TASK_ID)
    payload.update({k: v for k, v in fields.items() if v is not None})

    path = _stream_path()
    if path is not None:
        line = json.dumps(payload, ensure_ascii=False, default=str) + "\n"
        with _write_lock:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with open(path, "a", encoding="utf-8") as f:
                    f.write(line)
            except OSError:
                pass

    try:
        publish_event("harness_event", payload)
    except Exception:
        pass


def emit_session_start(
    *,
    trace_id: str,
    task_id: str,
    agent: str,
    lane: str,
    diagnostics_file: Optional[str] = None,
    workspace_fingerprint: Optional[str] = None,
) -> None:
    emit_harness_event(
        "session_start",
        traceId=trace_id,
        taskId=task_id,
        agent=agent,
        lane=lane,
        diagnosticsFile=diagnostics_file,
        workspaceFingerprint=workspace_fingerprint,
    )


def emit_session_end(
    *,
    trace_id: str,
    task_id: str,
    exit_reason: str,
    ok: bool,
    duration_ms: Optional[int] = None,
) -> None:
    emit_harness_event(
        "session_end",
        traceId=trace_id,
        taskId=task_id,
        exitReason=exit_reason,
        ok=ok,
        durationMs=duration_ms,
    )


def emit_step_exit(
    *,
    trace_id: str,
    task_id: str,
    exit_reason: str,
    ok: bool,
) -> None:
    emit_harness_event(
        "step_exit",
        traceId=trace_id,
        taskId=task_id,
        exitReason=exit_reason,
        ok=ok,
    )


def emit_turn_start(*, iteration: int, max_iterations: int, agent: Optional[str] = None) -> None:
    emit_harness_event(
        "turn_start",
        iteration=iteration,
        maxIterations=max_iterations,
        agent=agent,
    )


def emit_turn_end(
    *,
    iteration: int,
    max_iterations: int,
    tool_calls: Optional[list] = None,
    text_chars: int = 0,
) -> None:
    emit_harness_event(
        "turn_end",
        iteration=iteration,
        maxIterations=max_iterations,
        toolCalls=tool_calls or [],
        textChars=text_chars,
    )


def emit_usage_delta(
    *,
    iteration: int,
    prompt_tokens: int = 0,
    eval_tokens: int = 0,
    total_tokens: int = 0,
    prompt_tokens_static: Optional[int] = None,
    prompt_tokens_dynamic: Optional[int] = None,
    done_reason: Optional[str] = None,
    model: Optional[str] = None,
) -> None:
    emit_harness_event(
        "usage_delta",
        iteration=iteration,
        promptTokens=prompt_tokens,
        evalTokens=eval_tokens,
        totalTokens=total_tokens,
        promptTokensStatic=prompt_tokens_static,
        promptTokensDynamic=prompt_tokens_dynamic,
        doneReason=done_reason,
        model=model,
    )


def emit_tool_harness(
    phase: str,
    *,
    event_id: str,
    task_id: Optional[str],
    agent: str,
    tool_name: str,
    tool_args: Optional[Dict[str, Any]] = None,
    tool_success: Optional[bool] = None,
    duration_ms: Optional[int] = None,
    source: Optional[str] = None,
) -> None:
    if phase not in ("tool_start", "tool_end"):
        return
    emit_harness_event(
        phase,
        eventId=event_id,
        taskId=task_id,
        agent=agent,
        toolName=tool_name,
        toolArgs=tool_args,
        toolSuccess=tool_success,
        durationMs=duration_ms,
        source=source,
    )