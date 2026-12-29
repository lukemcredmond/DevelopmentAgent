"""Search step diagnostics and harness NDJSON on disk."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend import state
from backend.config import diagnostics_dir


def _match_query(hay: str, query: str, use_regex: bool) -> bool:
    if not query.strip():
        return True
    if use_regex:
        try:
            return re.search(query, hay, re.I) is not None
        except re.error:
            return query.lower() in hay.lower()
    return query.lower() in hay.lower()


def search_diagnostics(
    *,
    query: str = "",
    limit: int = 20,
    since_hours: float = 72,
    use_regex: bool = False,
    project_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    project = project_id or str(state.CURRENT_PROJECT_ID or "default-proj")
    root = diagnostics_dir(project)
    if not root.is_dir():
        return []
    cutoff = time.time() - max(0.0, since_hours) * 3600
    hits: List[tuple[float, Dict[str, Any]]] = []

    for path in sorted(root.glob("step-*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            if path.stat().st_mtime < cutoff:
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        blob = json.dumps(data, ensure_ascii=False, default=str)
        if not _match_query(blob, query, use_regex):
            continue
        hits.append(
            (
                path.stat().st_mtime,
                {
                    "kind": "step",
                    "path": str(path),
                    "taskId": data.get("taskId"),
                    "traceId": data.get("traceId"),
                    "exitReason": data.get("exitReason"),
                    "stepInvocationId": data.get("stepInvocationId"),
                    "agent": data.get("agent"),
                    "ok": data.get("ok"),
                },
            )
        )
        if len(hits) >= limit:
            break

    ndjson = root / "harness-events.ndjson"
    if ndjson.is_file() and len(hits) < limit:
        try:
            lines = ndjson.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for ln in reversed(lines[-5000:]):
            if not ln.strip():
                continue
            if not _match_query(ln, query, use_regex):
                continue
            try:
                ev = json.loads(ln)
            except json.JSONDecodeError:
                continue
            hits.append(
                (
                    ndjson.stat().st_mtime,
                    {"kind": "harness_event", "event": ev.get("event"), "line": ln[:500]},
                )
            )
            if len(hits) >= limit:
                break

    hits.sort(key=lambda x: x[0], reverse=True)
    return [h[1] for h in hits[:limit]]