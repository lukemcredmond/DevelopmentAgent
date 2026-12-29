"""Owning-file resolution and board metrics for one-card-per-file decomposition."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from backend import state
from backend.services.file_blocker import (
    infer_feature_edit_path_from_title,
    normalize_file_path,
    validate_dev_edit_target_path,
)


def _snake_case_label(text: str) -> str:
    raw = re.sub(r"[^a-zA-Z0-9]+", "_", str(text or "").strip().lower())
    raw = re.sub(r"_+", "_", raw).strip("_")
    return raw or "feature"


def _workspace_file_exists(rel_path: str) -> bool:
    norm = normalize_file_path(rel_path)
    if not norm:
        return False
    root = Path(str(state.WORKSPACE_DIR or "")).expanduser()
    try:
        return (root / norm).is_file()
    except OSError:
        return False


def _path_from_text_blob(blob: str) -> str:
    match = re.search(
        r"(lib/[\w./-]+\.(?:dart|yaml)|test/[\w./-]+\.dart|pubspec\.yaml|analysis_options\.yaml)",
        blob,
        re.I,
    )
    if not match:
        return ""
    candidate = normalize_file_path(match.group(1))
    if validate_dev_edit_target_path(candidate):
        return candidate
    return ""


def parse_plan_flows_section(outline: str) -> List[str]:
    """Extract flow/screen names from ## Flows in a plan outline."""
    text = str(outline or "").strip()
    if not text:
        return []
    match = re.search(r"(?im)^##\s*flows\s*$", text)
    if not match:
        return []
    section = text[match.end() :]
    next_header = re.search(r"(?m)^##\s+", section)
    if next_header:
        section = section[: next_header.start()]
    names: List[str] = []
    for line in section.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        bullet = re.match(r"^[-*]\s+(.+)$", stripped) or re.match(r"^\d+[.)]\s+(.+)$", stripped)
        if bullet:
            names.append(re.sub(r"\*\*", "", bullet.group(1)).strip())
    return names


def derive_owning_file_for_plan_child(
    hint: str,
    epic_title: str,
    *,
    outline: str = "",
) -> Tuple[str, bool]:
    """Return (workspace-relative path, newFile)."""
    hint_text = str(hint or "").strip()
    epic_text = str(epic_title or "").strip()
    combined = f"{hint_text} {epic_text}".strip()
    blob = combined

    explicit = _path_from_text_blob(hint_text)
    if explicit:
        return explicit, not _workspace_file_exists(explicit)

    inferred = infer_feature_edit_path_from_title(hint_text, epic_text)
    if inferred and validate_dev_edit_target_path(inferred):
        return inferred, not _workspace_file_exists(inferred)

    lower = combined.lower()
    service_kw = (
        "service",
        "provider",
        "schema",
        "database",
        "repository",
        "manager",
        "drift",
        "api client",
    )
    page_kw = ("screen", "page", "view", "route", "tab", "flow", "boot", "scaffold")
    base_name = _snake_case_label(hint_text or epic_text)

    for flow_name in parse_plan_flows_section(outline):
        if flow_name.lower() in lower or lower in flow_name.lower():
            flow_snake = _snake_case_label(flow_name)
            page_path = f"lib/pages/{flow_snake}.dart"
            if validate_dev_edit_target_path(page_path):
                return page_path, not _workspace_file_exists(page_path)

    if any(k in lower for k in service_kw):
        svc_path = f"lib/services/{base_name}.dart"
        if validate_dev_edit_target_path(svc_path):
            return svc_path, not _workspace_file_exists(svc_path)

    if any(k in lower for k in page_kw) or "implement" in lower:
        page_path = f"lib/pages/{base_name}.dart"
        if validate_dev_edit_target_path(page_path):
            return page_path, not _workspace_file_exists(page_path)

    epic_inferred = infer_feature_edit_path_from_title(epic_text, "")
    if epic_inferred and validate_dev_edit_target_path(epic_inferred):
        return epic_inferred, not _workspace_file_exists(epic_inferred)

    fallback = f"lib/pages/{_snake_case_label(epic_text or hint_text)}.dart"
    if validate_dev_edit_target_path(fallback):
        return fallback, not _workspace_file_exists(fallback)
    return "lib/main.dart", not _workspace_file_exists("lib/main.dart")


def resolve_task_owning_file(task: Dict[str, Any]) -> str:
    """Primary owning path for a task (explicit owningFile or resolved edit target)."""
    if not isinstance(task, dict):
        return ""
    raw = normalize_file_path(str(task.get("owningFile") or task.get("owning_file") or ""))
    if raw and validate_dev_edit_target_path(raw):
        return raw
    from backend.services.file_blocker import resolve_dev_edit_target_path

    resolved = normalize_file_path(str(resolve_dev_edit_target_path(task) or ""))
    if resolved and validate_dev_edit_target_path(resolved):
        return resolved
    paths = task.get("writePaths") or []
    if isinstance(paths, list) and paths:
        first = normalize_file_path(str(paths[0] or ""))
        if first and validate_dev_edit_target_path(first):
            return first
    return ""


def stamp_owning_file_on_task(task: Dict[str, Any]) -> str:
    """Ensure writePaths/lintSourceFile reflect owningFile; return path."""
    if not isinstance(task, dict):
        return ""
    owning = normalize_file_path(str(task.get("owningFile") or task.get("owning_file") or ""))
    if not owning:
        owning = resolve_task_owning_file(task)
    if not owning:
        return ""
    task["owningFile"] = owning
    paths = [str(p).strip() for p in (task.get("writePaths") or []) if str(p).strip()]
    if owning not in paths:
        paths.insert(0, owning)
    task["writePaths"] = paths[:8]
    if not task.get("lintSourceFile"):
        task["lintSourceFile"] = owning
    return owning


def find_open_owner_for_path(
    path: str,
    candidates: List[Dict[str, Any]],
    *,
    exclude_ids: Optional[Set[str]] = None,
) -> Optional[Dict[str, Any]]:
    from backend.agents.task_context import is_task_done

    norm = normalize_file_path(path)
    if not norm:
        return None
    exclude = exclude_ids or set()
    for task in candidates:
        if not isinstance(task, dict):
            continue
        tid = str(task.get("id") or "")
        if not tid or tid in exclude:
            continue
        if is_task_done(tid):
            continue
        owner_path = resolve_task_owning_file(task)
        if owner_path and normalize_file_path(owner_path) == norm:
            return task
    return None


def build_board_owning_file_metrics(
    board: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    from backend.agents.task_context import is_task_done, normalize_task

    board = board if board is not None else state.SHARED_BOARD
    file_to_cards: Dict[str, List[str]] = defaultdict(list)
    new_files = 0
    lanes = (
        "Features",
        "Backlog",
        "Pending Approval",
        "Refinement",
        "In Progress",
        "Needs PO",
        "Needs User",
        "Blocked",
        "Code Review",
        "QA",
    )
    for lane in lanes:
        for task in board.get(lane) or []:
            if not isinstance(task, dict):
                continue
            normalize_task(task)
            tid = str(task.get("id") or "")
            if not tid or is_task_done(tid):
                continue
            path = resolve_task_owning_file(task)
            if not path:
                continue
            file_to_cards[path].append(tid)
            if task.get("newFile"):
                new_files += 1
    multi = {p: ids for p, ids in file_to_cards.items() if len(ids) > 1}
    return {
        "distinctOwningFiles": len(file_to_cards),
        "cardsPerFile": {p: len(ids) for p, ids in sorted(file_to_cards.items())},
        "filesWithMultipleOwners": multi,
        "newFilesCreated": new_files,
    }
