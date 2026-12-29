"""Optional git worktree per Dev card for parallel independent cards."""

from __future__ import annotations

import os
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Tuple

from backend import state
from backend.services.workflow_settings import get_workflow_settings

_lock = threading.Lock()
_active_worktrees: dict[str, str] = {}


def worktrees_enabled(ws: Optional[dict] = None) -> bool:
    ws = ws or get_workflow_settings()
    return bool(ws.get("enableCardWorktrees"))


def _repo_root(workspace: Path) -> Optional[Path]:
    try:
        r = subprocess.run(
            ["git", "-C", str(workspace), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if r.returncode != 0:
            return None
        top = (r.stdout or "").strip()
        return Path(top) if top else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _worktree_base(repo_root: Path, ws: dict) -> Path:
    rel = str(ws.get("cardWorktreeBaseDir") or ".agent-worktrees").strip() or ".agent-worktrees"
    if os.path.isabs(rel):
        return Path(rel)
    return repo_root / rel


def prepare_card_worktree(task_id: str) -> Tuple[bool, str]:
    """Create or reuse a worktree for task_id. Returns (ok, workspace_path)."""
    if not worktrees_enabled():
        return False, str(state.WORKSPACE_DIR or "")
    tid = str(task_id or "").strip()
    if not tid:
        return False, str(state.WORKSPACE_DIR or "")
    ws = get_workflow_settings()
    workspace = Path(state.WORKSPACE_DIR or ".").resolve()
    repo = _repo_root(workspace)
    if repo is None:
        return False, str(workspace)
    with _lock:
        if tid in _active_worktrees:
            return True, _active_worktrees[tid]
        base = _worktree_base(repo, ws)
        base.mkdir(parents=True, exist_ok=True)
        safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in tid)[:48]
        target = base / safe_id
        if not target.is_dir():
            try:
                subprocess.run(
                    ["git", "worktree", "add", "--detach", str(target), "HEAD"],
                    cwd=str(repo),
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=True,
                )
            except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError):
                return False, str(workspace)
        _active_worktrees[tid] = str(target)
        return True, str(target)


@contextmanager
def card_worktree_scope(task_id: str) -> Iterator[str]:
    """Temporarily point WORKSPACE_DIR at card worktree when enabled."""
    prev = str(state.WORKSPACE_DIR or "")
    ok, path = prepare_card_worktree(task_id)
    if ok and path and path != prev:
        state.WORKSPACE_DIR = path
        try:
            yield path
        finally:
            state.WORKSPACE_DIR = prev
    else:
        yield prev


def release_card_worktree(task_id: str, *, remove: bool = False) -> None:
    tid = str(task_id or "").strip()
    with _lock:
        path = _active_worktrees.pop(tid, None)
    if not path or not remove:
        return
    try:
        subprocess.run(
            ["git", "worktree", "remove", "--force", path],
            capture_output=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass