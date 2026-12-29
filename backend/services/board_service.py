from typing import Any, Dict, List, Optional

from backend import state
from backend.agents.task_context import (
    all_task_ids,
    assign_unique_task_id,
    coerce_task_text,
    find_task_by_id,
    get_task_lane,
    init_new_task,
    init_refinement_fields,
    normalize_acceptance_criteria,
    normalize_task,
    record_task_decision,
    reset_refinement_fields,
    sort_backlog,
)
from backend.services.board_lanes import normalize_board_lanes
from backend.services.events import publish_event
from backend.services.logs import add_system_log
from backend.services.project_service import save_current_project_state
from backend.services.workflow_settings import get_workflow_settings


def publish_board_update(
    task_id: Optional[str] = None,
    lane: Optional[str] = None,
    source: str = "move",
    *,
    cleared: bool = False,
) -> None:
    """Push live board snapshot to SSE subscribers (slimmed + coalesced)."""
    from backend.services.events import publish_board_event_coalesced, slim_board_for_sse

    task = find_task_by_id(task_id) if task_id else None
    payload: Dict[str, Any] = {
        "board": slim_board_for_sse(state.SHARED_BOARD),
        "taskId": task_id,
        "lane": lane,
        "source": source,
        "taskTitle": task.get("title") if task else None,
        "projectId": state.CURRENT_PROJECT_ID,
    }
    if cleared:
        payload["cleared"] = True
    publish_board_event_coalesced(payload)


def publish_board_delta(
    task_id: Optional[str] = None,
    lane: Optional[str] = None,
    source: str = "sprint_step",
) -> None:
    """Push a single-task delta for sprint steps to avoid full board payloads."""
    from backend.services.events import _slim_task_for_sse, publish_event

    if not task_id:
        publish_board_update(source=source)
        return
    task = find_task_by_id(task_id)
    if not task:
        publish_board_update(task_id, lane, source=source)
        return
    target_lane = lane or get_task_lane(task_id) or str(task.get("status") or "Backlog")
    publish_event(
        "board",
        {
            "delta": True,
            "taskId": task_id,
            "lane": target_lane,
            "task": _slim_task_for_sse(dict(task)),
            "source": source,
            "taskTitle": task.get("title"),
            "projectId": state.CURRENT_PROJECT_ID,
        },
    )


def move_board_stage(
    task_id: str,
    target_lane: str,
    *,
    honor_dev_claim_gate: bool = True,
    park_kind: str = "",
    park_msg: str = "",
) -> str:
    requested_lane = str(target_lane)
    from backend.services.board_lanes import canonical_lane

    canon = canonical_lane(requested_lane, board=state.SHARED_BOARD)
    if not canon:
        from backend.services.board_lanes import BASE_LANES

        return f"Error: unknown lane '{requested_lane}'; valid: {', '.join(BASE_LANES)}"
    target_lane = canon
    claim_block_reason = ""
    final_lane = requested_lane
    with state.STATE_LOCK:
        needle = str(task_id)
        matches: List[tuple[str, Dict[str, Any]]] = []
        for lane, tasks in state.SHARED_BOARD.items():
            for task in tasks:
                if str(task.get("id", "")) == needle:
                    matches.append((lane, task))

        if not matches:
            return f"Error: Task '{task_id}' was not found on the board."

        source_lane, active_task = matches[0]
        normalize_task(active_task)
        if active_task.get("workType") == "feature" and target_lane != "Features":
            return (
                f"Error: Feature '{task_id}' is stationary — it cannot move to '{target_lane}'."
            )
        if len(matches) == 1 and source_lane == target_lane:
            return f"Task {task_id} is already in '{target_lane}'."
        if requested_lane == "Needs User":
            from backend.services.needs_user_guard import (
                apply_needs_user_brief,
                build_needs_user_brief,
                needs_user_options_look_generic,
                should_park_in_needs_user,
            )

            admission_kind = str(park_kind or active_task.get("needsUserKind") or "stuck_loop")
            admission_msg = str(
                park_msg or active_task.get("userQuestion") or active_task.get("needsUserReason") or ""
            )
            brief = build_needs_user_brief(
                active_task,
                kind=admission_kind,
                raw_msg=admission_msg,
            )
            park_ok, park_reason = should_park_in_needs_user(active_task, brief)
            if not park_ok:
                return (
                    f"Error: Cannot move task {task_id} to 'Needs User' ({park_reason}). "
                    "Lint, tool, and explore blockers stay In Progress for Developer to fix autonomously."
                )
            existing_opts = active_task.get("needsUserOptions")
            if not existing_opts and brief.get("options"):
                apply_needs_user_brief(active_task, brief)
            elif needs_user_options_look_generic(existing_opts, task=active_task):
                apply_needs_user_brief(active_task, brief)
        if (
            target_lane == "In Progress"
            and honor_dev_claim_gate
            and source_lane not in ("In Progress", "Code Review", "QA")
        ):
            from backend.services.task_spec_validation import dev_claim_blocked

            prepare_task_for_dev_claim(active_task)
            claim_block = dev_claim_blocked(active_task, get_workflow_settings())
            if claim_block:
                criteria = list(active_task.get("acceptanceCriteria") or [])
                ac_limit = max(
                    1,
                    min(
                        MAX_AC_FOR_IMPLEMENTATION,
                        int(get_workflow_settings().get("splitCardWhenAcOver") or 3),
                    ),
                )
                required_spec_present = bool(
                    str(active_task.get("description") or "").strip()
                    and str(active_task.get("scope") or "").strip()
                    and str(active_task.get("testPlan") or "").strip()
                )
                if len(criteria) > ac_limit and required_spec_present:
                    chunks = [
                        criteria[index : index + ac_limit]
                        for index in range(0, len(criteria), ac_limit)
                    ]
                    children = [
                        {
                            "title": f"{active_task.get('title', task_id)} ({index + 1}/{len(chunks)})",
                            "description": active_task.get("description"),
                            "acceptanceCriteria": chunk,
                            "scope": active_task.get("scope"),
                            "outOfScope": active_task.get("outOfScope"),
                            "testPlan": active_task.get("testPlan"),
                            "userStory": active_task.get("userStory"),
                            "workType": "implementation",
                            "requiresDev": True,
                            "requiresQa": True,
                            "priority": active_task.get("priority", 100),
                        }
                        for index, chunk in enumerate(chunks)
                    ]
                    split_result = append_backlog_tasks(
                        children, split_from_task_id=str(task_id)
                    )
                    if split_result.startswith("Added "):
                        return (
                            f"Task {task_id} was too large for Dev and was split by "
                            f"acceptance criteria. {split_result}"
                        )
                claim_block_reason = claim_block
                target_lane = "Needs PO"
                record_task_decision(
                    str(task_id),
                    state.ACTIVE_SPRINT_AGENT or "System",
                    "dev_claim_blocked",
                    claim_block,
                    "Moved to Needs PO; complete the spec or split the card before Dev.",
                )

        for lane in list(state.SHARED_BOARD.keys()):
            state.SHARED_BOARD[lane] = [
                t for t in state.SHARED_BOARD[lane] if str(t.get("id", "")) != needle
            ]

        if source_lane == "Needs User" and target_lane != "Needs User":
            from backend.services.needs_user_guard import clear_needs_user_reason_hash

            clear_needs_user_reason_hash(active_task)

        try:
            from backend.services.sprint_ping_pong import maybe_clear_ping_pong_on_lane_change

            maybe_clear_ping_pong_on_lane_change(active_task, target_lane)
        except Exception:
            pass

        active_task["status"] = target_lane
        normalize_task(active_task)
        if target_lane == "Needs User":
            try:
                from backend.services.needs_user_guard import ensure_needs_user_brief

                ensure_needs_user_brief(active_task)
            except Exception:
                pass
        if target_lane not in state.SHARED_BOARD:
            return f"Error: unknown lane '{target_lane}'."
        if target_lane == "Refinement":
            reset_refinement_fields(active_task)
        state.SHARED_BOARD[target_lane].append(active_task)
        if target_lane == "Done":
            from backend.agents.task_context import on_task_completed

            on_task_completed(active_task["id"])
            # Card is finished — drop any armed backup steps and go back to primary models.
            try:
                from backend.services.backup_model import (
                    clear_backup_remaining,
                    restore_all_primary_models,
                )

                clear_backup_remaining(active_task)
                restore_all_primary_models(reason=f"{active_task['id']} reached Done")
            except Exception:
                pass
        record_task_decision(
            active_task["id"],
            state.ACTIVE_SPRINT_AGENT or "System",
            "move",
            f"Moved from '{source_lane}' to '{target_lane}'",
        )
        save_current_project_state()
        publish_board_update(task_id, target_lane, source="move")
        try:
            from backend.services.sprint_report import record_lane_move

            split_parent = bool(active_task.get("splitSuperseded")) and target_lane == "Done"
            record_lane_move(
                str(active_task.get("id") or task_id),
                coerce_task_text(active_task.get("title", task_id)),
                source_lane,
                target_lane,
                source="split" if split_parent else "move",
                split_superseded=split_parent,
            )
        except Exception:
            pass
        moved_to_done = target_lane == "Done"
        final_lane = target_lane
    if moved_to_done or final_lane in ("Backlog", "Refinement", "Pending Approval", "Blocked"):
        try:
            from backend.services.blocked_lane import sync_blocked_lane

            sync_blocked_lane(persist=True)
        except Exception:
            pass
    if claim_block_reason:
        return (
            f"Could not move task {task_id} to '{requested_lane}': {claim_block_reason} "
            f"Card is in '{final_lane}'."
        )
    return f"Successfully moved task {task_id} to '{final_lane}'."


def claim_ready_backlog_tasks(limit: int = 5) -> List[str]:
    """Move up to N refinement-ready backlog tasks into In Progress, by priority."""
    from backend.agents.task_context import next_claimable_backlog_task

    claimed: List[str] = []
    for _ in range(max(1, min(limit, 50))):
        task = next_claimable_backlog_task()
        if not task:
            break
        task_id = str(task["id"])
        move_board_stage(task_id, "In Progress")
        record_task_decision(task_id, "User", "claim", "Claimed from Backlog (bulk)")
        claimed.append(task_id)
    if claimed:
        add_system_log(
            "System",
            "success",
            f"Claimed {len(claimed)} ready card(s) → In Progress",
        )
    return claimed


def clear_all_board_tasks() -> None:
    """Remove all tasks from every board lane; keep workspace files and brief."""
    from backend.services.board_snapshots import write_board_snapshot

    normalize_board_lanes(state.SHARED_BOARD)
    try:
        write_board_snapshot(
            state.CURRENT_PROJECT_ID,
            state.SHARED_BOARD,
            project_name=state.PROJECT_NAME,
            force=True,
        )
    except Exception:
        pass
    for lane in list(state.SHARED_BOARD.keys()):
        state.SHARED_BOARD[lane] = []
    state.ACTIVE_SPRINT_TASK_ID = None
    state.ACTIVE_SPRINT_AGENT = None
    state.ALLOW_DONE_RETRY = False
    save_current_project_state(force_board=True)
    publish_board_update(source="clear_tasks", cleared=True)
    add_system_log("System", "info", "All board tasks cleared")


def _enrich_task_from_po(raw: Dict[str, Any]) -> Dict[str, Any]:
    task = dict(raw)
    if "acceptanceCriteria" not in task and "acceptance_criteria" in task:
        task["acceptanceCriteria"] = task.pop("acceptance_criteria")
    task["acceptanceCriteria"] = normalize_acceptance_criteria(task.get("acceptanceCriteria"))
    if "description" in task:
        task["description"] = coerce_task_text(task["description"])
    if "title" in task:
        task["title"] = coerce_task_text(task["title"])
    if "blockedBy" not in task and "blocked_by" in task:
        task["blockedBy"] = task.pop("blocked_by")
    if not isinstance(task.get("blockedBy"), list):
        task["blockedBy"] = []
    task.setdefault("priority", 100)
    if "workType" not in task and "work_type" in task:
        task["workType"] = task.pop("work_type")
    if "requiresDev" not in task and "requires_dev" in task:
        task["requiresDev"] = task.pop("requires_dev")
    if "requiresQa" not in task and "requires_qa" in task:
        task["requiresQa"] = task.pop("requires_qa")
    if "createdBy" not in task and "created_by" in task:
        task["createdBy"] = task.pop("created_by")
    for snake, camel in (
        ("user_story", "userStory"),
        ("test_plan", "testPlan"),
        ("out_of_scope", "outOfScope"),
    ):
        if camel not in task and snake in task:
            task[camel] = task.pop(snake)
    if "workType" not in task:
        combined = f"{task.get('title', '')} {task.get('description', '')}".lower()
        planning_kw = ("decompose", "backlog", "split", "clarify", "plan", "epic", "user stor")
        if any(k in combined for k in planning_kw):
            task["workType"] = "planning"
            task.setdefault("requiresDev", False)
            task.setdefault("requiresQa", False)
        else:
            task.setdefault("workType", "implementation")
            task.setdefault("requiresDev", True)
            task.setdefault("requiresQa", True)
    task.setdefault("createdBy", "po")
    from backend.services.po_task_paths import stamp_write_paths_on_po_task

    stamp_write_paths_on_po_task(task)
    from backend.services.owning_file import stamp_owning_file_on_task

    stamp_owning_file_on_task(task)
    return task


def _new_task_lane() -> str:
    ws = get_workflow_settings()
    if ws.get("requireBacklogApproval"):
        return "Pending Approval"
    if ws.get("requireBacklogRefinement"):
        return "Refinement"
    return "Backlog"


MAX_AC_FOR_IMPLEMENTATION = 3
OVERSIZE_DESC_CHARS = 800
_OVERSIZE_VERBS = (
    "implement",
    "add",
    "create",
    "build",
    "refactor",
    "migrate",
    "integrate",
    "wire",
    "fix",
    "update",
    "remove",
    "delete",
)


def prepare_task_for_dev_claim(task: Dict[str, Any]) -> None:
    """Fill spec gaps and trim an oversized description so Dev claim can succeed.

    Extra description text is kept on scope. Empty testPlan is copied from AC.
    """
    desc = str(task.get("description") or "").strip()
    ac = [str(c).strip() for c in (task.get("acceptanceCriteria") or []) if str(c).strip()]
    if desc and not str(task.get("scope") or "").strip():
        task["scope"] = desc
    if not str(task.get("userStory") or "").strip() and desc:
        task["userStory"] = desc
    if not str(task.get("testPlan") or "").strip() and ac:
        task["testPlan"] = "; ".join(ac[:5])
    if len(desc) <= OVERSIZE_DESC_CHARS:
        return
    if not ac or not str(task.get("testPlan") or "").strip():
        return
    keep = desc[:OVERSIZE_DESC_CHARS]
    if " " in keep:
        trimmed = keep.rsplit(" ", 1)[0].strip()
        if trimmed:
            keep = trimmed
    overflow = desc[len(keep) :].strip()
    task["description"] = keep
    if overflow:
        scope = str(task.get("scope") or "").strip()
        if overflow not in scope:
            task["scope"] = f"{scope}\n{overflow}".strip() if scope else overflow


def is_oversized_implementation(
    task: Dict[str, Any],
    *,
    settings: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Return a rejection reason if this card is too large for one focused pass."""
    if task.get("requiresDev") is False:
        return None
    if str(task.get("workType") or "") == "planning":
        return None
    if settings is None:
        settings = get_workflow_settings()
    configured = int(settings.get("splitCardWhenAcOver") or MAX_AC_FOR_IMPLEMENTATION)
    ac_limit = max(1, min(MAX_AC_FOR_IMPLEMENTATION, configured))
    ac = task.get("acceptanceCriteria") or []
    if len(ac) > ac_limit:
        return (
            f"Too many acceptance criteria ({len(ac)} > {ac_limit}). "
            "Split into smaller cards via add_backlog_tasks."
        )
    desc = str(task.get("description") or "")
    if len(desc) > OVERSIZE_DESC_CHARS:
        return (
            f"Description is {len(desc)} chars, max {OVERSIZE_DESC_CHARS} — "
            "shorten, do not add scope."
        )
    lower = desc.lower()
    verb_hits = sum(1 for v in _OVERSIZE_VERBS if v in lower)
    if verb_hits >= 6:
        return (
            f"Description spans too many concerns ({verb_hits} action verbs). "
            "Split into the smallest achievable cards — one focused change each."
        )
    return None


def _resolve_reuse_requester(source_id: Optional[str], proposed: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if source_id:
        requester = find_task_by_id(source_id)
        if requester:
            return requester
    active_id = state.ACTIVE_SPRINT_TASK_ID
    if active_id:
        requester = find_task_by_id(str(active_id))
        if requester:
            return requester
    feature_id = proposed.get("featureId")
    if feature_id:
        from backend.services.feature_service import find_feature_by_id

        feature = find_feature_by_id(str(feature_id))
        if feature:
            return feature
    return None


def append_backlog_tasks(
    tasks: List[Dict[str, Any]],
    *,
    split_from_task_id: Optional[str] = None,
) -> str:
    """Add tasks to Backlog (or Pending Approval). Optionally split a source task to Done.

    Same-request cards (similarity >= REUSE_THRESHOLD) are not recreated — the existing
    card is linked and its outcomes are attached to the requester instead.
    Oversized implementation cards are rejected with a split instruction.
    """
    if not tasks:
        return "Error: No tasks provided."

    from backend.services.feature_similarity import (
        apply_same_request_reuse,
        find_same_request_match,
        iter_board_tasks,
        link_related_features,
    )

    with state.STATE_LOCK:
        lane = _new_task_lane()
        state.SHARED_BOARD.setdefault(lane, [])
        existing_ids = all_task_ids()
        prepared: List[Dict[str, Any]] = []
        id_map: Dict[str, str] = {}
        oversize_errors: List[str] = []

        for i, raw in enumerate(tasks):
            task = _enrich_task_from_po(raw)
            oversize = is_oversized_implementation(task)
            if oversize:
                title = task.get("title") or f"item {i + 1}"
                oversize_errors.append(f"'{title}': {oversize}")
                continue
            po_ref = task.get("id")
            new_id = assign_unique_task_id(task, preserve_po_ref=True, existing_ids=existing_ids)
            if po_ref is not None:
                id_map[str(po_ref)] = new_id
            elif str(i) not in id_map:
                id_map[str(i)] = new_id
            prepared.append(task)

        if oversize_errors and not prepared:
            return (
                "Error: Card(s) too large for one focused pass — split into smallest parts:\n- "
                + "\n- ".join(oversize_errors)
            )

        batch_ids = {str(t["id"]) for t in prepared}
        source_id = str(split_from_task_id) if split_from_task_id else None
        prior_candidates = iter_board_tasks(
            exclude_ids=batch_ids | ({source_id} if source_id else set())
        )
        added_tasks: List[Dict[str, Any]] = []
        reused_msgs: List[str] = []

        for task in prepared:
            remapped: List[str] = []
            for ref in task.get("blockedBy") or []:
                ref_str = str(ref)
                if ref_str in id_map:
                    remapped.append(id_map[ref_str])
                elif ref_str in existing_ids:
                    remapped.append(ref_str)
                else:
                    remapped.append(ref_str)
            task["blockedBy"] = remapped

            requester = _resolve_reuse_requester(source_id, task)
            from backend.services.owning_file import (
                find_open_owner_for_path,
                resolve_task_owning_file,
                stamp_owning_file_on_task,
            )

            stamp_owning_file_on_task(task)
            owning_path = resolve_task_owning_file(task)
            exclude_for_owner = batch_ids | {str(t["id"]) for t in added_tasks}
            if owning_path:
                file_owner = find_open_owner_for_path(
                    owning_path,
                    prior_candidates + added_tasks,
                    exclude_ids=exclude_for_owner,
                )
                if file_owner:
                    msg = apply_same_request_reuse(
                        requester,
                        file_owner,
                        score=1.0,
                        reasons=[f"same owning file `{owning_path}`"],
                        duplicate=task,
                    )
                    if "Deferred duplicate merge" not in msg:
                        reused_msgs.append(msg)
                        continue

            match_result = find_same_request_match(
                task,
                exclude_ids=batch_ids | {str(t["id"]) for t in added_tasks},
                pool=prior_candidates + added_tasks,
            )
            if match_result:
                match, score, reasons = match_result
                msg = apply_same_request_reuse(
                    requester,
                    match,
                    score=score,
                    reasons=reasons,
                    duplicate=task,
                )
                if "Deferred duplicate merge" not in msg:
                    reused_msgs.append(msg)
                    continue

            if source_id:
                related = list(task.get("relatedTaskIds") or [])
                if source_id not in related:
                    related.append(source_id)
                task["relatedTaskIds"] = related
            init_new_task(task)
            link_related_features(
                task,
                exclude_ids=batch_ids,
                candidates=prior_candidates + added_tasks,
            )
            task["status"] = lane
            if lane == "Refinement":
                init_refinement_fields(task)
            from backend.services.task_sdd_inherit import apply_feature_sdd_defaults

            apply_feature_sdd_defaults(task)
            from backend.services.card_delivery import sync_card_delivery_fields

            sync_card_delivery_fields(task)
            state.SHARED_BOARD[lane].append(task)
            added_tasks.append(task)
            from backend.services.task_spec_validation import spec_readiness

            readiness = spec_readiness(task)
            if not readiness.get("ok"):
                missing = ", ".join(readiness.get("missing") or [])
                record_task_decision(
                    str(task["id"]),
                    state.ACTIVE_SPRINT_AGENT or "Product Owner",
                    "spec",
                    "Spec not dev-ready",
                    missing,
                )
                add_system_log(
                    "System",
                    "warning",
                    f"Task {task['id']} spec gaps: {missing}",
                )
            for warn in readiness.get("warnings") or []:
                record_task_decision(
                    str(task["id"]),
                    "System",
                    "spec",
                    "Spec recommendation",
                    warn,
                )

        if lane == "Backlog":
            sort_backlog()

        if source_id and added_tasks:
            source_task = find_task_by_id(source_id)
            if source_task:
                n = len(added_tasks)
                record_task_decision(
                    source_id,
                    state.ACTIVE_SPRINT_AGENT or "Product Owner",
                    "split",
                    f"Split into {n} subtask(s)",
                    f"Original card replaced by: {', '.join(t['id'] for t in added_tasks)}",
                )
                related = list(source_task.get("relatedTaskIds") or [])
                for t in added_tasks:
                    tid = str(t["id"])
                    if tid not in related:
                        related.append(tid)
                source_task["relatedTaskIds"] = related
                source_task["subtaskIds"] = [str(t["id"]) for t in added_tasks]
                source_task["splitSuperseded"] = True
                source_task["splitChildTaskIds"] = [str(t["id"]) for t in added_tasks]
                source_task["requiresDev"] = False
                source_task["requiresQa"] = False
                needle = source_id
                for ln in list(state.SHARED_BOARD.keys()):
                    state.SHARED_BOARD[ln] = [
                        t for t in state.SHARED_BOARD[ln] if str(t.get("id", "")) != needle
                    ]
                source_task["status"] = "Done"
                state.SHARED_BOARD.setdefault("Done", []).append(source_task)
                from backend.agents.task_context import on_task_completed

                on_task_completed(source_id)
                record_task_decision(
                    source_id,
                    state.ACTIVE_SPRINT_AGENT or "Product Owner",
                    "move",
                    "Moved from split source to 'Done'",
                )

        save_current_project_state()
        publish_board_update(source="append_tasks")

        for t in added_tasks:
            try:
                from backend.services.task_spec_markdown import sync_task_spec_docs

                sync_task_spec_docs(str(t["id"]))
            except Exception:
                pass
        if source_id:
            try:
                from backend.services.task_spec_markdown import sync_task_spec_docs

                sync_task_spec_docs(source_id)
            except Exception:
                pass

        parts: List[str] = []
        if added_tasks:
            ids = ", ".join(str(t["id"]) for t in added_tasks)
            parts.append(f"Added {len(added_tasks)} task(s) to '{lane}': {ids}.")
        if reused_msgs:
            parts.extend(reused_msgs)
        if oversize_errors:
            parts.append(
                "Skipped oversized card(s) — split into smallest parts:\n- "
                + "\n- ".join(oversize_errors)
            )
        if not parts:
            return "No tasks added."
        result_msg = " ".join(parts) if len(parts) == 1 else "\n".join(parts)

    try:
        from backend.services.blocked_lane import sync_blocked_lane

        sync_blocked_lane(persist=True)
    except Exception:
        pass
    return result_msg
