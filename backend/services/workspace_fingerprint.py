"""Workspace binding for agent steps (claw session_store fingerprint pattern)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Optional, Tuple

from backend import state


def canonical_workspace_root() -> Path:
    raw = str(getattr(state, "WORKSPACE_DIR", "") or "./workspace").strip()
    path = Path(raw).expanduser()
    try:
        return path.resolve()
    except OSError:
        return path.absolute()


def workspace_fingerprint(root: Optional[Path] = None) -> str:
    base = root if root is not None else canonical_workspace_root()
    digest = hashlib.sha256(str(base).encode("utf-8")).hexdigest()
    return digest[:16]


def stamp_active_workspace() -> Tuple[str, str]:
    root = canonical_workspace_root()
    fp = workspace_fingerprint(root)
    state.ACTIVE_WORKSPACE_FINGERPRINT = fp  # type: ignore[attr-defined]
    state.ACTIVE_WORKSPACE_ROOT = str(root)  # type: ignore[attr-defined]
    return str(root), fp


def workspace_write_guard_ok() -> Tuple[bool, str]:
    """Refuse writes when sprint workspace changed mid-step."""
    root = canonical_workspace_root()
    fp = workspace_fingerprint(root)
    expected = str(getattr(state, "ACTIVE_WORKSPACE_FINGERPRINT", "") or "").strip()
    if not expected:
        return True, ""
    if fp != expected:
        return (
            False,
            f"Workspace fingerprint mismatch (expected {expected}, now {fp}). "
            f"Refusing write to avoid phantom completion in wrong tree ({root}).",
        )
    expected_root = str(getattr(state, "ACTIVE_WORKSPACE_ROOT", "") or "").strip()
    if expected_root:
        try:
            if os.path.realpath(expected_root) != os.path.realpath(str(root)):
                return False, "Workspace root path changed during step — write refused."
        except OSError:
            pass
    return True, ""