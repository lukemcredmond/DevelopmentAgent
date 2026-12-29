"""Deterministic feature similarity scoring and task linking."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set, Tuple

from backend import state
from backend.agents.task_context import find_task_by_id, is_task_done, normalize_task
from backend.services.board_service import publish_board_update
from backend.services.logs import add_system_log

RELATED_THRESHOLD = 0.35
BLOCKED_THRESHOLD = 0.65
REUSE_THRESHOLD = 0.75  # Same-request: skip create and reuse existing card

STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "for",
        "to",
        "of",
        "in",
        "on",
        "with",
        "is",
        "are",
        "be",
        "as",
        "at",
        "by",
        "from",
        "this",
        "that",
        "it",
        "user",
        "feature",
        "implement",
        "add",
        "create",
        "update",
        "support",
    }
)

DOMAIN_KEYWORDS = frozenset(
    {
        "auth",
        "login",
        "logout",
        "api",
        "bloc",
        "user",
        "admin",
        "database",
        "db",
        "ui",
        "screen",
        "widget",
        "test",
        "qa",
        "payment",
        "order",
        "cart",
        "profile",
        "settings",
        "notification",
        "search",
        "cache",
        "sync",
        "security",
        "token",
        "session",
    }
)


def _tokenize(text: str) -> Set[str]:
    tokens = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {t for t in tokens if len(t) > 1 and t not in STOPWORDS}


def _task_text(task: Dict[str, Any]) -> str:
    normalize_task(task)
    parts = [str(task.get("title", "")), str(task.get("description", ""))]
    return " ".join(parts)


def _file_path_tokens(task: Dict[str, Any]) -> Set[str]:
    paths: Set[str] = set()
    for f in task.get("files") or []:
        if isinstance(f, str):
            paths.add(f)
        elif isinstance(f, dict) and f.get("path"):
            paths.add(str(f["path"]))
    tokens: Set[str] = set()
    for path in paths:
        for part in re.split(r"[/\\._-]+", path.lower()):
            if len(part) > 2:
                tokens.add(part)
    return tokens


def score_task_similarity(
    new_task: Dict[str, Any],
    candidate: Dict[str, Any],
) -> Tuple[float, List[str]]:
    """Return similarity score in [0, 1] and human-readable reasons."""
    new_tokens = _tokenize(_task_text(new_task))
    cand_tokens = _tokenize(_task_text(candidate))
    if not new_tokens or not cand_tokens:
        return 0.0, []

    intersection = new_tokens & cand_tokens
    union = new_tokens | cand_tokens
    jaccard = len(intersection) / len(union) if union else 0.0

    domain_new = new_tokens & DOMAIN_KEYWORDS
    domain_cand = cand_tokens & DOMAIN_KEYWORDS
    domain_overlap = domain_new & domain_cand
    domain_bonus = 0.15 * min(len(domain_overlap), 3) / 3 if domain_overlap else 0.0

    path_new = _file_path_tokens(new_task)
    path_cand = _file_path_tokens(candidate)
    path_overlap = path_new & path_cand
    path_bonus = 0.1 if path_overlap else 0.0

    title_new = str(new_task.get("title", "")).lower()
    title_cand = str(candidate.get("title", "")).lower()
    title_bonus = 0.0
    if title_new and title_cand and (title_new in title_cand or title_cand in title_new):
        title_bonus = 0.2

    score = min(1.0, jaccard + domain_bonus + path_bonus + title_bonus)
    reasons: List[str] = []
    if intersection:
        reasons.append(f"shared terms: {', '.join(sorted(intersection)[:5])}")
    if domain_overlap:
        reasons.append(f"domain: {', '.join(sorted(domain_overlap)[:3])}")
    if path_overlap:
        reasons.append(f"paths: {', '.join(sorted(path_overlap)[:3])}")
    if title_bonus:
        reasons.append("similar titles")
    return score, reasons


def iter_board_tasks(exclude_ids: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    exclude = exclude_ids or set()
    tasks: List[Dict[str, Any]] = []
    for lane_tasks in state.SHARED_BOARD.values():
        for task in lane_tasks:
            tid = str(task.get("id", ""))
            if tid and tid not in exclude:
                tasks.append(task)
    return tasks


def link_related_features(
    task: Dict[str, Any],
    *,
    exclude_ids: Optional[Set[str]] = None,
    candidates: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    """Link task to similar existing features. Returns ids that were linked."""
    normalize_task(task)
    task_id = str(task.get("id", ""))
    exclude = set(exclude_ids or [])
    exclude.add(task_id)
    pool = candidates if candidates is not None else iter_board_tasks(exclude_ids=exclude)

    linked: List[str] = []
    related_ids: List[str] = list(task.get("relatedTaskIds") or [])
    blocked: List[str] = list(task.get("blockedBy") or [])

    scored: List[Tuple[float, Dict[str, Any], List[str]]] = []
    for candidate in pool:
        cand_id = str(candidate.get("id", ""))
        if not cand_id or cand_id in exclude:
            continue
        score, reasons = score_task_similarity(task, candidate)
        if score >= RELATED_THRESHOLD:
            scored.append((score, candidate, reasons))

    scored.sort(key=lambda x: x[0], reverse=True)

    for score, candidate, reasons in scored[:5]:
        cand_id = str(candidate["id"])
        if cand_id not in related_ids:
            related_ids.append(cand_id)
            linked.append(cand_id)

        if score >= BLOCKED_THRESHOLD and not is_task_done(cand_id):
            if cand_id not in blocked:
                blocked.append(cand_id)

        other = find_task_by_id(cand_id)
        if other:
            normalize_task(other)
            reverse_related = list(other.get("relatedTaskIds") or [])
            if task_id and task_id not in reverse_related:
                reverse_related.append(task_id)
                other["relatedTaskIds"] = reverse_related

        reason_text = "; ".join(reasons) if reasons else f"score {score:.2f}"
        add_system_log(
            "Product Owner",
            "info",
            f"Linked '{task.get('title', task_id)}' ↔ related: {cand_id} ({reason_text})",
        )

    task["relatedTaskIds"] = related_ids
    task["blockedBy"] = blocked
    if linked:
        publish_board_update(task_id, source="related_features")
    return linked


def find_same_request_match(
    candidate: Dict[str, Any],
    *,
    exclude_ids: Optional[Set[str]] = None,
    pool: Optional[List[Dict[str, Any]]] = None,
    threshold: float = REUSE_THRESHOLD,
) -> Optional[Tuple[Dict[str, Any], float, List[str]]]:
    """Return the best board task that covers the same request, if any."""
    exclude = set(exclude_ids or set())
    cand_id = str(candidate.get("id") or "")
    if cand_id:
        exclude.add(cand_id)
    tasks = pool if pool is not None else iter_board_tasks(exclude_ids=exclude)
    best: Optional[Tuple[Dict[str, Any], float, List[str]]] = None
    for other in tasks:
        other_id = str(other.get("id", ""))
        if not other_id or other_id in exclude:
            continue
        # Feature epics are parents, not implementation duplicates
        if str(other.get("workType") or "") == "feature":
            continue
        score, reasons = score_task_similarity(candidate, other)
        if score < threshold:
            continue
        if best is None or score > best[1]:
            best = (other, score, reasons)
    return best


SPRINT_MERGE_COUNTERS: Dict[str, int] = {"mergedThisSprint": 0, "deferredMerges": 0}


def reset_sprint_merge_counters() -> None:
    SPRINT_MERGE_COUNTERS["mergedThisSprint"] = 0
    SPRINT_MERGE_COUNTERS["deferredMerges"] = 0


def get_sprint_merge_counters() -> Dict[str, int]:
    return dict(SPRINT_MERGE_COUNTERS)


def _union_acceptance_criteria(existing: List[Any], extra: List[Any]) -> List[str]:
    seen: Set[str] = set()
    out: List[str] = []
    for item in list(existing or []) + list(extra or []):
        text = str(item or "").strip()
        if not text:
            continue
        key = re.sub(r"\s+", " ", text.lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def merge_safe(canonical: Dict[str, Any]) -> Tuple[bool, str]:
    from backend.agents.task_context import get_task_lane

    dev_steps = int(canonical.get("devStepCount") or 0)
    if dev_steps > 0:
        return False, "dev_started"
    cid = str(canonical.get("id") or "")
    lane = get_task_lane(cid) if cid else str(canonical.get("status") or "")
    if lane == "In Progress":
        return False, "in_progress"
    return True, ""


def merge_duplicate_into_canonical(
    duplicate: Dict[str, Any],
    canonical: Dict[str, Any],
    *,
    source: str = "duplicate_merge",
) -> Tuple[List[str], bool]:
    """Fold duplicate AC/description/paths into canonical when merge_safe."""
    from backend.services.task_field_history import record_task_field_change

    if not isinstance(duplicate, dict) or not isinstance(canonical, dict):
        return [], False
    if duplicate is canonical:
        return [], False

    normalize_task(canonical)
    canonical_id = str(canonical.get("id") or "")
    dup_id = str(duplicate.get("id") or "proposed")

    safe, defer_reason = merge_safe(canonical)
    if not safe:
        SPRINT_MERGE_COUNTERS["deferredMerges"] = int(
            SPRINT_MERGE_COUNTERS.get("deferredMerges") or 0
        ) + 1
        add_system_log(
            "Product Owner",
            "warning",
            f"duplicate_merge_deferred: cannot merge {dup_id} into {canonical_id} ({defer_reason})",
        )
        if dup_id and dup_id != canonical_id:
            live = find_task_by_id(dup_id)
            if live:
                normalize_task(live)
                live["duplicateOfTaskId"] = canonical_id
                related = list(live.get("relatedTaskIds") or [])
                if canonical_id and canonical_id not in related:
                    related.append(canonical_id)
                live["relatedTaskIds"] = related
                blocked = list(live.get("blockedBy") or [])
                if canonical_id and canonical_id not in blocked:
                    blocked.append(canonical_id)
                live["blockedBy"] = blocked
                publish_board_update(dup_id, source="duplicate_merge_deferred")
        return [], False

    changed: List[str] = []
    before_ac = list(canonical.get("acceptanceCriteria") or [])
    merged_ac = _union_acceptance_criteria(
        before_ac,
        list(duplicate.get("acceptanceCriteria") or []),
    )
    if merged_ac != before_ac:
        if canonical_id:
            record_task_field_change(
                canonical_id,
                "acceptanceCriteria",
                merged_ac,
                old_value=before_ac,
                source=source,
            )
        canonical["acceptanceCriteria"] = merged_ac
        changed.append("acceptanceCriteria")

    before_desc = str(canonical.get("description") or "").strip()
    extra_desc = str(duplicate.get("description") or "").strip()
    if extra_desc and extra_desc not in before_desc:
        header = f"## Merged from {dup_id}"
        new_desc = f"{before_desc}\n\n{header}\n{extra_desc}".strip() if before_desc else f"{header}\n{extra_desc}"
        if canonical_id:
            record_task_field_change(
                canonical_id,
                "description",
                new_desc,
                old_value=before_desc,
                source=source,
            )
        canonical["description"] = new_desc
        changed.append("description")

    from backend.services.owning_file import resolve_task_owning_file, stamp_owning_file_on_task

    canon_path = resolve_task_owning_file(canonical)
    dup_path = resolve_task_owning_file(duplicate)
    if dup_path and not canon_path:
        canonical["owningFile"] = dup_path
        stamp_owning_file_on_task(canonical)
        changed.append("owningFile")
    elif dup_path:
        paths = [str(p).strip() for p in (canonical.get("writePaths") or []) if str(p).strip()]
        if dup_path not in paths:
            paths.append(dup_path)
            canonical["writePaths"] = paths[:8]
            changed.append("writePaths")

    for key in ("blockedBy", "relatedTaskIds"):
        merged_list = list(canonical.get(key) or [])
        for raw in duplicate.get(key) or []:
            val = str(raw or "").strip()
            if val and val not in merged_list and val != canonical_id:
                merged_list.append(val)
        if merged_list != list(canonical.get(key) or []):
            canonical[key] = merged_list
            changed.append(key)

    if dup_id and dup_id != canonical_id and dup_id != "proposed":
        live_dup = find_task_by_id(dup_id)
        if live_dup:
            from backend.services.board_service import move_board_stage

            live_dup["duplicateOfTaskId"] = canonical_id
            move_board_stage(dup_id, "Done")

    SPRINT_MERGE_COUNTERS["mergedThisSprint"] = int(
        SPRINT_MERGE_COUNTERS.get("mergedThisSprint") or 0
    ) + 1
    if canonical_id:
        publish_board_update(canonical_id, source=source)
    return changed, True


def apply_same_request_reuse(
    requester: Optional[Dict[str, Any]],
    match: Dict[str, Any],
    *,
    score: float = 0.0,
    reasons: Optional[List[str]] = None,
    duplicate: Optional[Dict[str, Any]] = None,
) -> str:
    """Link requester ↔ match, merge duplicate payload when safe. Returns status message."""
    from backend.agents.task_context import (
        append_dependency_outcome,
        build_dependency_outcome,
        get_task_lane,
    )

    normalize_task(match)
    match_id = str(match.get("id", ""))
    match_lane = get_task_lane(match_id) or str(match.get("status") or "?")
    done = is_task_done(match_id)
    reason_text = "; ".join(reasons or []) if reasons else f"score {score:.2f}"

    merge_payload = duplicate if isinstance(duplicate, dict) else None
    if merge_payload is not None and merge_payload is not match and not done:
        changed, merged = merge_duplicate_into_canonical(merge_payload, match)
        if merged:
            if requester:
                normalize_task(requester)
                requester_id = str(requester.get("id", ""))
                related = list(requester.get("relatedTaskIds") or [])
                if match_id and match_id not in related:
                    related.append(match_id)
                requester["relatedTaskIds"] = related
            fields = ", ".join(changed) if changed else "acceptanceCriteria"
            add_system_log(
                "Product Owner",
                "info",
                f"Merged duplicate into {match_id} ({fields}) — {reason_text}",
            )
            status = "Done" if done else match_lane
            return (
                f"Merged duplicate into {match_id} ({status}) — {reason_text}. "
                f"Updated: {fields}. Do not recreate."
            )
        if not str(merge_payload.get("id") or ""):
            merge_payload["duplicateOfTaskId"] = match_id
            related = list(merge_payload.get("relatedTaskIds") or [])
            if match_id and match_id not in related:
                related.append(match_id)
            merge_payload["relatedTaskIds"] = related
            blocked = list(merge_payload.get("blockedBy") or [])
            if match_id and match_id not in blocked:
                blocked.append(match_id)
            merge_payload["blockedBy"] = blocked
            return (
                f"Deferred duplicate merge into {match_id} — {reason_text}. "
                "Creating linked follow-up."
            )

    if requester:
        normalize_task(requester)
        requester_id = str(requester.get("id", ""))
        related = list(requester.get("relatedTaskIds") or [])
        if match_id and match_id not in related:
            related.append(match_id)
        requester["relatedTaskIds"] = related

        reverse = list(match.get("relatedTaskIds") or [])
        if requester_id and requester_id not in reverse:
            reverse.append(requester_id)
            match["relatedTaskIds"] = reverse

        has_useful = bool(match.get("decisions") or match.get("files") or done)
        if has_useful:
            outcome = build_dependency_outcome(match)
            if not done:
                outcome["completedAt"] = f"in-flight ({match_lane})"
                outcome["summary"] = (
                    f"[In flight / {match_lane}] {outcome.get('summary', '')}"
                )[:400]
            append_dependency_outcome(requester, outcome)

        if not done:
            blocked = list(requester.get("blockedBy") or [])
            if match_id and match_id not in blocked and match_id != requester_id:
                blocked.append(match_id)
            requester["blockedBy"] = blocked

        add_system_log(
            "Product Owner",
            "info",
            f"Reused existing {match_id} ({match_lane}) for '{requester.get('title', requester_id)}' "
            f"— same request ({reason_text})",
        )

    status = "Done" if done else match_lane
    return (
        f"Reused existing {match_id} ({status}) — same request ({reason_text}). "
        "Outcomes attached. Do not recreate."
    )
