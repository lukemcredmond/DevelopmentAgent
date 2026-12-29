"""Step-start workspace file snapshot for per-step diff scope in diagnostics."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from backend import state


def _workspace_root() -> Path:
    return Path(state.WORKSPACE_DIR or ".").resolve()


def _git_available(root: Path) -> bool:
    try:
        r = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return r.returncode == 0 and "true" in (r.stdout or "").lower()
    except (OSError, subprocess.TimeoutExpired):
        return False


def _git_porcelain(root: Path) -> List[str]:
    try:
        r = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if r.returncode != 0:
            return []
        return [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
    except (OSError, subprocess.TimeoutExpired):
        return []


def capture_step_start_file_snapshot() -> Dict[str, Any]:
    root = _workspace_root()
    snap: Dict[str, Any] = {"source": "none", "lines": []}
    if _git_available(root):
        snap["source"] = "git"
        snap["lines"] = _git_porcelain(root)
        return snap
    snap["source"] = "empty"
    return snap


def _paths_from_porcelain(lines: List[str]) -> Set[str]:
    paths: Set[str] = set()
    for ln in lines:
        if len(ln) < 4:
            continue
        path_part = ln[3:].strip()
        if " -> " in path_part:
            path_part = path_part.split(" -> ", 1)[1].strip()
        if path_part:
            paths.add(path_part.replace("\\", "/"))
    return paths


def compute_files_changed_since_step_start(
    start_snap: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Diff git porcelain from step start to now."""
    start = start_snap if start_snap is not None else state.STEP_START_FILE_SNAPSHOT
    if not isinstance(start, dict) or start.get("source") != "git":
        return {"filesChangedThisStep": [], "stepDiffSummary": {"added": [], "modified": [], "deleted": []}}
    before_lines = list(start.get("lines") or [])
    now_lines = _git_porcelain(_workspace_root())
    before = _paths_from_porcelain(before_lines)
    after = _paths_from_porcelain(now_lines)
    added = sorted(after - before)
    removed = sorted(before - after)
    modified: List[str] = []
    for p in sorted(before & after):
        b_stat = next((ln for ln in before_lines if ln[3:].strip().endswith(p)), "")
        a_stat = next((ln for ln in now_lines if ln[3:].strip().endswith(p)), "")
        if b_stat[:2] != a_stat[:2]:
            modified.append(p)
    changed = sorted(set(added) | set(modified) | set(removed))
    return {
        "filesChangedThisStep": changed,
        "stepDiffSummary": {"added": added, "modified": modified, "deleted": removed},
    }