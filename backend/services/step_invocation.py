"""Durable per-step invocation reconciliation (accepted → running → terminal)."""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass, asdict
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Optional

from backend import state
from backend.config import diagnostics_dir


class InvocationStatus(str, Enum):
    ACCEPTED = "accepted"
    RUNNING = "running"
    UNCERTAIN = "uncertain"
    TERMINAL = "terminal"


@dataclass
class StepInvocationRecord:
    invocation_id: str
    session_trace_id: str
    task_id: str
    agent: str
    status: str
    accepted_at_ms: int
    updated_at_ms: int
    workspace_fingerprint: str = ""
    workspace_root: str = ""
    diagnostics_file: str = ""
    uncertainty_reason: str = ""
    outcome: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _invocation_path(invocation_id: str) -> Path:
    project = str(state.CURRENT_PROJECT_ID or "default")
    root = diagnostics_dir(project) / "invocations"
    root.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in invocation_id)
    return root / f"{safe}.json"


def accept_step_invocation(
    *,
    trace_id: str,
    task_id: str,
    agent: str,
    diagnostics_file: str,
    workspace_fingerprint: str = "",
    workspace_root: str = "",
) -> StepInvocationRecord:
    record = StepInvocationRecord(
        invocation_id=uuid.uuid4().hex,
        session_trace_id=trace_id,
        task_id=task_id,
        agent=agent,
        status=InvocationStatus.ACCEPTED.value,
        accepted_at_ms=_now_ms(),
        updated_at_ms=_now_ms(),
        workspace_fingerprint=workspace_fingerprint,
        workspace_root=workspace_root,
        diagnostics_file=diagnostics_file,
    )
    state.ACTIVE_STEP_INVOCATION_ID = record.invocation_id  # type: ignore[attr-defined]
    _atomic_write(_invocation_path(record.invocation_id), record.to_dict())
    return record


def mark_invocation_running(invocation_id: Optional[str] = None) -> None:
    iid = invocation_id or str(getattr(state, "ACTIVE_STEP_INVOCATION_ID", "") or "")
    if not iid:
        return
    _update(iid, status=InvocationStatus.RUNNING.value)


def mark_invocation_uncertain(reason: str, invocation_id: Optional[str] = None) -> None:
    iid = invocation_id or str(getattr(state, "ACTIVE_STEP_INVOCATION_ID", "") or "")
    if not iid:
        return
    _update(
        iid,
        status=InvocationStatus.UNCERTAIN.value,
        uncertainty_reason=str(reason or "")[:500],
    )


def mark_invocation_terminal(
    outcome: str,
    *,
    invocation_id: Optional[str] = None,
) -> None:
    iid = invocation_id or str(getattr(state, "ACTIVE_STEP_INVOCATION_ID", "") or "")
    if not iid:
        return
    _update(
        iid,
        status=InvocationStatus.TERMINAL.value,
        outcome=str(outcome or "")[:300],
        uncertainty_reason="",
    )


def _update(invocation_id: str, **fields: Any) -> None:
    path = _invocation_path(invocation_id)
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    data.update(fields)
    data["updated_at_ms"] = _now_ms()
    _atomic_write(path, data)


def _atomic_write(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_invocation(invocation_id: str) -> Optional[Dict[str, Any]]:
    path = _invocation_path(invocation_id)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None