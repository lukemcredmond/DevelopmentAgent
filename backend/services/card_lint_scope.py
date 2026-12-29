"""Scope project lint findings to the files a sprint card owns."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set, Tuple

_LINT_OWNERSHIP_EXCLUDE = frozenset(
    {
        "readme.md",
        "pubspec.yaml",
        "pubspec.lock",
        "analysis_options.yaml",
        "pubspec.yaml",
    }
)


def _norm_path(path: str) -> str:
    return str(path or "").replace("\\", "/").strip().lstrip("/")


def _basename(path: str) -> str:
    n = _norm_path(path)
    return n.split("/")[-1] if n else ""


def _is_excluded_ownership_path(path: str) -> bool:
    base = _basename(path).lower()
    if base in _LINT_OWNERSHIP_EXCLUDE:
        return True
    if base.endswith(".md") and base == "readme.md":
        return True
    return False


def task_owned_source_paths(
    task: Dict[str, Any],
    *,
    extra_paths: Optional[Set[str]] = None,
) -> Set[str]:
    """Paths this card is allowed to fix lint for (not README/pubspec-only context)."""
    owned: Set[str] = set()
    if not isinstance(task, dict):
        return owned

    for f in task.get("files") or []:
        if isinstance(f, dict):
            p = str(f.get("path") or "").strip()
        else:
            p = str(f or "").strip()
        if p and not _is_excluded_ownership_path(p):
            owned.add(_norm_path(p))

    lint_src = str(task.get("lintSourceFile") or "").strip()
    if lint_src and not _is_excluded_ownership_path(lint_src):
        owned.add(_norm_path(lint_src))

    progress = task.get("lastStepProgress") if isinstance(task.get("lastStepProgress"), dict) else {}
    target = str((progress or {}).get("resolvedEditTarget") or "").strip()
    if target and not _is_excluded_ownership_path(target):
        owned.add(_norm_path(target))

    title = str(task.get("title") or "")
    if title.startswith("Lint: "):
        p = title[6:].strip()
        if p and not _is_excluded_ownership_path(p):
            owned.add(_norm_path(p))

    if extra_paths:
        for p in extra_paths:
            if p and not _is_excluded_ownership_path(p):
                owned.add(_norm_path(p))

    return owned


def _path_matches_owned(diag_path: str, owned: Set[str]) -> bool:
    norm = _norm_path(diag_path)
    if not norm or not owned:
        return False
    base = _basename(norm)
    for o in owned:
        if norm == o or norm.endswith("/" + o) or o.endswith("/" + norm):
            return True
        if _basename(o) == base and base:
            return True
        if o in norm or norm in o:
            return True
    return False


def card_scoped_diagnostics(
    task: Dict[str, Any],
    diagnostics: Optional[List[Dict[str, Any]]],
    *,
    extra_paths: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """Filter project diagnostics to paths owned by this card."""
    if not diagnostics:
        return []
    owned = task_owned_source_paths(task, extra_paths=extra_paths)
    if not owned:
        return []
    out: List[Dict[str, Any]] = []
    for d in diagnostics:
        if not isinstance(d, dict):
            continue
        path = str(d.get("file") or "").strip()
        if path and _path_matches_owned(path, owned):
            out.append(d)
    return out


def step_write_paths_from_trace() -> Set[str]:
    """Paths written successfully during the active step trace."""
    paths: Set[str] = set()
    try:
        from backend.services.step_diagnostics import get_active_trace

        trace = get_active_trace()
        if not trace:
            return paths
        for entry in getattr(trace, "tools_log", None) or []:
            if not isinstance(entry, dict) or not entry.get("success"):
                continue
            name = str(entry.get("toolName") or "")
            if name not in ("write_file", "apply_patch"):
                continue
            summary = str(entry.get("summary") or "")
            m = re.match(r"^([^\s(]+)", summary.strip())
            if m:
                p = m.group(1).strip()
                if p and not p.startswith("Error"):
                    paths.add(_norm_path(p))
    except Exception:
        pass
    return paths


def apply_scoped_lint_to_task(
    task: Dict[str, Any],
    cmd_result: Any,
    *,
    extra_paths: Optional[Set[str]] = None,
) -> Tuple[List[Dict[str, Any]], bool, bool]:
    """
    Store scoped diagnostics on task; return (owned_diags, scoped_clean, project_dirty).

    scoped_clean: no owned findings (or no ownership — treat as clean with project debt logged separately).
    project_dirty: whole project still has findings.
    """
    all_diags = list(getattr(cmd_result, "diagnostics", None) or [])
    outcome = str(getattr(cmd_result, "outcome", "") or "")
    if outcome == "ok" or not all_diags:
        task["lastCommandDiagnostics"] = []
        task["projectLintDiagnostics"] = []
        task.pop("projectLintFindingsCount", None)
        task.pop("projectLintFilesCount", None)
        return [], True, False

    writes = step_write_paths_from_trace()
    extra = set(extra_paths or set()) | writes
    owned = card_scoped_diagnostics(task, all_diags, extra_paths=extra)
    project_dirty = bool(all_diags) and str(getattr(cmd_result, "outcome", "") or "") != "ok"

    if owned:
        scoped_clean = False
    else:
        # No owned paths or no owned findings: do not block this card on foreign lint.
        scoped_clean = True

    task["projectLintDiagnostics"] = all_diags[:80]
    task["lastCommandDiagnostics"] = owned[:50] if owned else []
    if project_dirty and scoped_clean:
        files = len({str(d.get("file") or "") for d in all_diags if d.get("file")})
        task["projectLintFindingsCount"] = len(all_diags)
        task["projectLintFilesCount"] = files
    else:
        task.pop("projectLintFindingsCount", None)
        task.pop("projectLintFilesCount", None)

    return owned, scoped_clean, project_dirty


def card_has_owned_lint_to_fix(task: Dict[str, Any]) -> bool:
    diags = task.get("lastCommandDiagnostics") or []
    return isinstance(diags, list) and len(diags) > 0


def foreign_lint_only_stall(task: Dict[str, Any]) -> bool:
    """True when project lint debt exists but this card has no owned findings to fix."""
    if int(task.get("projectLintFindingsCount") or 0) <= 0:
        return False
    owned = task.get("lastCommandDiagnostics") or []
    return not (isinstance(owned, list) and owned)


def task_owns_path(task: Dict[str, Any], path: str) -> bool:
    """Whether a workspace path belongs to this card (workspace repair reopen)."""
    if not path:
        return False
    owned = task_owned_source_paths(task)
    if owned and _path_matches_owned(path, owned):
        return True
    norm = _norm_path(path)
    for f in task.get("files") or []:
        fp = str(f.get("path") if isinstance(f, dict) else f or "").replace("\\", "/")
        if norm in fp or fp.endswith(norm) or norm.endswith(fp):
            return True
    lint_src = str(task.get("lintSourceFile") or "").strip()
    if lint_src and (norm.endswith(lint_src) or lint_src in norm):
        return True
    title = str(task.get("title") or "")
    if path in title or _basename(norm) in title:
        return True
    for entry in reversed(task.get("transcript") or []):
        if not isinstance(entry, dict):
            continue
        blob = str(entry.get("content") or entry.get("summary") or "")
        if norm in blob.replace("\\", "/"):
            return True
    return False
