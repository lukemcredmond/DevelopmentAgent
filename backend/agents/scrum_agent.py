import hashlib
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Generator, List, Mapping, Optional, Sequence, Tuple, Union

from ollama._types import Message

from backend import state
from backend.agents.agent_run import (
    append_streaming_text,
    append_streaming_thinking,
    finish_run,
    get_active_run,
    start_run,
    update_run,
)
from backend.agents.task_context import (
    find_task_by_id,
    get_task_lane,
    is_task_done,
    normalize_task,
    record_task_transcript,
    sync_task_files_from_transcript,
)
from backend.agents.tools import ToolRegistry
from backend.services.logs import add_system_log
from backend.agents.tool_outcomes import parse_run_command_exit
from backend.services.diagnostics_parser import parse_command_diagnostics
from backend.services.parallel_tools import partition_tool_calls
from backend.services.llm_tool_recovery import (
    apply_tool_call_recovery,
    assistant_message_to_chat_dict,
    looks_like_raw_tool_markup,
    normalize_tool_arguments,
    unwrap_llm_text,
)
from backend.services.tool_execution_service import ToolExecutionResult, execute_tool
from backend.services.tool_json_recovery import (
    default_arguments_for_tool_recovery,
    is_invalid_tool_json_error,
    parse_tool_name_from_invalid_json_error,
    synthetic_tool_call_chat_result,
)
from backend.services.workflow_settings import get_workflow_settings
from backend.storage.memory_engine import create_memory_engine

ChatMessage = Union[Mapping[str, Any], Message]

SAME_ARGS_FAILURE_LIMIT = 3
PATH_TOOL_SAME_ARGS_FAILURE_LIMIT = 2
PATH_TOOL_NAMES = frozenset({"read_file", "list_dir", "grep", "glob_file_search", "apply_patch", "write_file"})
_SYNTHETIC_READ_CONTINUE = "__SYNTHETIC_READ_CONTINUE__"


def _task_ac_description_text(task: Optional[Dict[str, Any]]) -> str:
    if not task:
        return ""
    normalize_task(task)
    parts = [str(task.get("title") or ""), str(task.get("description") or "")]
    for ac in task.get("acceptanceCriteria") or []:
        parts.append(str(ac))
    return " ".join(parts).lower()


def _task_suggests_dependency_verify_only(task: Optional[Dict[str, Any]]) -> bool:
    """True when AC looks like check/verify dependency, not add/update."""
    text = _task_ac_description_text(task)
    if not text:
        return False
    verify = (
        "verify",
        "confirm",
        "check",
        "installed",
        "present",
        "exists",
        "already",
        "declared",
        "listed",
        "contains",
        "includes",
        "version",
    )
    edit = (
        "add ",
        "install",
        "update",
        "upgrade",
        "include",
        "pin ",
        "bump",
        "ensure dependency",
        "add dependency",
    )
    has_verify = any(m in text for m in verify)
    has_edit = any(m in text for m in edit)
    return has_verify and not has_edit


def _read_file_followup_system_message(
    path: str,
    *,
    task: Optional[Dict[str, Any]] = None,
) -> str:
    path_lower = path.lower().replace("\\", "/")
    is_manifest = path_lower.endswith("pubspec.yaml") or path_lower.endswith("package.json")
    if is_manifest and _task_suggests_dependency_verify_only(task):
        return (
            f"read_file succeeded for '{path}'. Use the tool message above to answer the AC "
            "(find package names/versions such as firebase_auth). "
            "Do not apply_patch unless the AC requires changing dependencies — "
            "then update_board or run grep if you still need a smaller snippet."
        )
    dep_hint = ""
    if is_manifest:
        dep_hint = (
            " This task requires dependency updates — call apply_patch now to add "
            "the required plugins/dependencies. Do not respond with text."
        )
    return (
        f"read_file succeeded for '{path}'. Use apply_patch on this path next — "
        "copy old_text verbatim from the read_file output above. "
        "Do not stop until edits are written."
        f"{dep_hint}"
    )


def _manifest_read_observation_hint(path_lower: str, task: Optional[Dict[str, Any]]) -> str:
    if not (path_lower.endswith("pubspec.yaml") or path_lower.endswith("package.json")):
        return ""
    if _task_suggests_dependency_verify_only(task):
        return " Dependency manifest — answer AC from tool output; patch only if AC requires edits."
    return " Dependency file — apply_patch required next."
SAME_ARGS_SUCCESS_LIMIT = 3  # early-stop after repeated identical successes
_FAILURE_LOCK = threading.Lock()


def _log_duplicate_skip(
    *,
    agent: str,
    tool_name: str,
    arguments: Dict[str, Any],
    tool_output: str,
    task_id: Optional[str],
    run_id: Optional[str],
    success: bool = True,
) -> None:
    """Keep skipped/blocked duplicates visible in the tool log (and so in Flow)."""
    try:
        from backend.services.tool_execution_service import log_duplicate_skip_event

        log_duplicate_skip_event(
            agent=agent,
            tool_name=tool_name,
            arguments=arguments,
            tool_output=tool_output,
            task_id=task_id,
            run_id=run_id,
            success=success,
        )
    except Exception:
        pass
    try:
        from backend.agents.tool_outcomes import summarize_tool_args
        from backend.services.step_diagnostics import get_active_trace, log_tool

        if get_active_trace():
            status = "blocked" if not success else "skipped"
            summary = f"{status} duplicate {summarize_tool_args(tool_name, arguments)}"
            log_tool(tool_name, success, summary[:300], duration_ms=0)
    except Exception:
        pass


def _duplicate_loop_stop_message(
    tool_name: str,
    arguments: Dict[str, Any],
    same_success: int,
) -> str:
    from backend.services.duplicate_tool_policy import (
        _duplicate_args_summary,
        _suggested_next_after_duplicate,
    )

    summary = _duplicate_args_summary(tool_name, arguments)
    args_clause = f" ({summary})" if summary else ""
    return (
        f"Stopped: loop detected — '{tool_name}' invoked {same_success + 1} time(s) this step "
        f"with identical arguments{args_clause}. Tool output and workspace are unchanged. "
        f"{_suggested_next_after_duplicate(tool_name, arguments)}"
    )


def _resolve_in_step_duplicate_replay(
    tool_name: str,
    arguments: Dict[str, Any],
    live_task: Optional[Dict[str, Any]],
    same_success: int,
    *,
    limit: int = SAME_ARGS_SUCCESS_LIMIT,
) -> Optional[Tuple[str, bool]]:
    from backend.services.duplicate_tool_policy import (
        apply_duplicate_loop_breaker_to_output,
        duplicate_loop_should_hard_stop,
    )
    from backend.services.tool_cache import resolve_duplicate_replay

    if duplicate_loop_should_hard_stop(same_success, limit=limit):
        return None
    replay = resolve_duplicate_replay(tool_name, arguments, live_task)
    if not replay:
        return None
    body, success = replay
    body = apply_duplicate_loop_breaker_to_output(
        tool_name,
        arguments,
        body,
        identical_prior_successes=same_success,
        limit=limit,
    )
    return body, success


def _dev_step_needs_more_tools(tools_used: set[str], task_id: Optional[str]) -> bool:
    """True when a Developer sprint step should not exit on text-only LLM output."""
    if state.ACTIVE_SPRINT_AGENT != "Developer" or not task_id:
        return False
    if tools_used & {"write_file", "apply_patch"}:
        return False
    if get_task_lane(task_id) != "In Progress":
        return False
    return True


def _looks_like_plan_response(content: str) -> bool:
    lower = content.lower()
    if "following steps remain" in lower or "steps remain" in lower:
        return True
    if "to complete the task" in lower:
        return True
    if re.search(r"next\s+\d+\s+things", lower):
        return True
    if "next steps" in lower or "things to do" in lower:
        return True
    if "we need to" in lower or "remaining steps" in lower:
        return True
    if "here's what" in lower or "here is what" in lower:
        return True
    if "the following" in lower:
        return True
    return bool(re.search(r"(?m)^\s*\d+\.", content))


_PLAN_REJECTION_MESSAGE = (
    "Do not respond with a plan or numbered steps. You already read the file — "
    "call apply_patch or write_file now using the read_file output above."
)

_PO_IDLE_GREETING_MARKERS = (
    "ready to act",
    "ready to assist",
    "please provide the product brief",
    "please provide the brief",
    "provide the product brief",
    "provide the brief",
    "share the product brief",
    "share your brief",
    "any new feature",
    "new feature requests",
    "how can i assist",
    "how may i assist",
)

_PO_BOARD_TOOLS = frozenset({"update_board", "add_backlog_tasks", "add_subtasks"})
_PO_READONLY_TOOLS = frozenset(
    {"list_dir", "grep", "glob_file_search", "read_file", "search_code", "semantic_search", "graph_query"}
)
_PO_OUTLINE_READONLY_TOOLS = frozenset(
    {"list_dir", "grep", "glob_file_search", "read_file", "search_code"}
)

_PO_IDLE_REJECTION_MESSAGE = (
    "You are already in an active project step. Task Detail and the project brief are in the "
    "user message above; tool results (list_dir, grep, read_file) are in prior tool messages. "
    "Do not ask the user to paste the brief again. Use those results and call update_board, "
    "add_backlog_tasks, add_subtasks, or reply with the JSON format requested in Task Detail."
)

_PO_CLARIFICATION_PLAN_REJECTION = (
    "You are the Product Owner clarifying requirements for the Developer — not implementing code. "
    "Do not list development steps or tell the Developer how to build the feature. "
    'Reply with a JSON object: {"description": "...", "acceptanceCriteria": ["..."], '
    '"briefAddition": "..."} — that JSON is applied automatically. '
    "Optionally call update_board with the same fields to move the task to In Progress. "
    "Do not restate the JSON after the card has moved."
)

_PO_BACKLOG_JSON_REJECTION = (
    "You returned a markdown plan outline. This step requires ONLY a JSON object with an "
    "`epics` array. Do not repeat the outline — convert it to epics + children JSON."
)

_DEV_NATIVE_TOOLS_HINT = (
    "When tools are registered for this step, use native tool_calls only. "
    "Do not emit markdown fences, XML, or JSON code blocks for tool invocations."
)


def po_execute_step_tools(
    registry_tools: list,
    *,
    role: str,
    task_id: Optional[str],
    json_only_split: bool = False,
    plan_outline_no_tools: bool = False,
) -> tuple[list, bool]:
    """Resolve Ollama tool schemas for a PO execute_step call.

    Returns (tools, json_only_backlog) where json_only_backlog is True for
    PLANNING_BACKLOG (outline already in prompt — no workspace exploration) or
    PO card split (JSON array in content — avoids huge add_backlog_tasks schema).
    """
    from backend.services.sprint_service import (
        PLANNING_BACKLOG_TASK_ID,
        PLANNING_OUTLINE_TASK_ID,
        is_planning_task_id,
    )

    tools = list(registry_tools or [])
    if json_only_split and role == "Product Owner":
        return [], True
    if plan_outline_no_tools and role == "Product Owner":
        return [], True
    json_only_backlog = role == "Product Owner" and (task_id or "") == PLANNING_BACKLOG_TASK_ID
    if json_only_backlog:
        return [], True
    planning_step = is_planning_task_id(task_id)
    if role == "Product Owner" and (task_id or "") == PLANNING_OUTLINE_TASK_ID:
        tools = [
            t
            for t in tools
            if isinstance(t, dict)
            and (t.get("function") or {}).get("name") in _PO_OUTLINE_READONLY_TOOLS
        ]
    elif role == "Product Owner" and planning_step:
        # Qwen (and similar) will dump XML tool tags if schemas are omitted.
        # Keep explore tools so native tool_calls work; XML in content is recovered.
        tools = [
            t
            for t in tools
            if isinstance(t, dict)
            and (t.get("function") or {}).get("name") in _PO_READONLY_TOOLS
        ]
    elif role == "Product Owner":
        from backend.agents.task_context import get_task_lane as _get_po_lane

        po_lane = _get_po_lane(task_id or "")
        if po_lane == "Needs PO":
            tools = [
                t
                for t in tools
                if isinstance(t, dict)
                and (t.get("function") or {}).get("name") == "update_board"
            ]
    return tools, False


def _looks_like_po_implementation_plan(content: str, task_id: Optional[str] = None) -> bool:
    """Dev-style step lists while acting as PO (especially Needs PO clarification)."""
    if _looks_like_po_work_product(content):
        return False
    lower = (content or "").lower()
    if "follow these steps" in lower or "follow theses steps" in lower:
        return True
    if "develop the" in lower and re.search(r"(?m)^\s*\d+\.", content or ""):
        return True
    lane = get_task_lane(task_id) if task_id else get_task_lane(state.ACTIVE_SPRINT_TASK_ID or "")
    if lane == "Needs PO":
        return _looks_like_plan_response(content)
    return False


def _po_rejection_system_message(content: str, task_id: Optional[str]) -> str:
    from backend.services.brief_service import looks_like_usable_plan_outline
    from backend.services.sprint_service import PLANNING_BACKLOG_TASK_ID

    from backend.services.plan_outline_quality import looks_like_markdown_plan_attempt

    if (task_id or "") == PLANNING_BACKLOG_TASK_ID and (
        looks_like_usable_plan_outline(content, strict=False)
        or looks_like_markdown_plan_attempt(content)
    ):
        return _PO_BACKLOG_JSON_REJECTION
    lane = get_task_lane(task_id) if task_id else ""
    if lane == "Needs PO" and _looks_like_po_implementation_plan(content, task_id):
        return _PO_CLARIFICATION_PLAN_REJECTION
    return _PO_IDLE_REJECTION_MESSAGE


def _looks_like_po_idle_greeting(content: str) -> bool:
    lower = (content or "").lower()
    if not lower.strip():
        return False
    if any(m in lower for m in _PO_IDLE_GREETING_MARKERS):
        return True
    if "product owner" in lower and ("provide" in lower or "share" in lower) and "brief" in lower:
        return True
    return False


def _looks_like_po_work_product(content: str) -> bool:
    text = (content or "").strip()
    if not text:
        return False
    lower = text.lower()
    if '"acceptancecriteria"' in lower or '"description"' in lower:
        return True
    if text.startswith("[") and ("title" in lower or "acceptance" in lower):
        return True
    if text.startswith("{") and ("acceptancecriteria" in lower or "executionplan" in lower):
        return True
    return False


def _memory_is_noisy_for_prompt(memory: Dict[str, Any]) -> bool:
    """Drop lessons that teach the model to repeat XML dumps or closed-client errors."""
    content = str(memory.get("content") or "")
    if looks_like_raw_tool_markup(content):
        return True
    lower = content.lower()
    if "client has been closed" in lower:
        return True
    if "system message must be at the beginning" in lower:
        return True
    return False


def _po_step_should_reject_text_only(
    content: str,
    tools_used: set[str],
    task_id: Optional[str],
) -> bool:
    """PO must not exit on onboarding chat after exploration tools or with task context."""
    if state.ACTIVE_SPRINT_AGENT != "Product Owner":
        return False
    if not (content or "").strip():
        return False
    if _looks_like_po_work_product(content):
        return False
    from backend.services.brief_service import looks_like_usable_plan_outline
    from backend.services.feature_service import looks_like_usable_plan_epics
    from backend.services.llm_tool_recovery import looks_like_raw_tool_markup
    from backend.services.plan_outline_quality import looks_like_markdown_plan_attempt
    from backend.services.sprint_service import (
        PLANNING_BACKLOG_TASK_ID,
        PLANNING_OUTLINE_TASK_ID,
        PLANNING_TASK_ID,
    )

    if looks_like_raw_tool_markup(content):
        return True
    if (task_id or "") == PLANNING_OUTLINE_TASK_ID and (
        looks_like_usable_plan_outline(content, strict=False)
        or looks_like_markdown_plan_attempt(content)
    ):
        return False
    if (task_id or "") in (PLANNING_BACKLOG_TASK_ID, PLANNING_TASK_ID) and looks_like_usable_plan_epics(
        content
    ):
        return False
    if task_id and get_task_lane(task_id) == "Needs PO" and _looks_like_po_implementation_plan(content, task_id):
        return True
    if _looks_like_po_idle_greeting(content):
        return bool(task_id or tools_used)
    explored = bool(tools_used & _PO_READONLY_TOOLS)
    acted = bool(tools_used & _PO_BOARD_TOOLS)
    if explored and not acted:
        return True
    return False


class ScrumAgent:
    def __init__(
        self,
        role: str,
        model: str,
        system_prompt: str,
        ollama_url: str = "http://localhost:11434",
    ):
        self.role = role
        self.model = model
        self._role_primary_model = model
        self.system_prompt = system_prompt
        self.ollama_url = ollama_url.rstrip("/")
        from backend.storage.memory_engine import create_memory_engine

        self.memory = create_memory_engine(ollama_url=self.ollama_url)
        self.registry = ToolRegistry()
        self.assigned_skills: List[str] = []
        self._provider = None
        self._provider_host: Optional[str] = None
        self._provider_timeout: Optional[float] = None
        self._client = None
        self._client_host: Optional[str] = None
        self._client_timeout: Optional[float] = None
        self._last_memories_used: List[Dict[str, Any]] = []
        self._decisions_in_prompt: int = 0
        self._last_chat_error_type: Optional[str] = None
        self._last_chat_error: Optional[str] = None
        self._step_num_ctx: Optional[int] = None
        self._step_num_ctx_model: Optional[str] = None
        self._truncated_tool_json_retries: int = 0
        self._step_num_predict: Optional[int] = None
        self._po_num_predict_bumped: bool = False
        self._length_ctx_retried: bool = False
        self._logged_ctx_clamp: bool = False

    def register_tool(self, tool) -> None:
        self.registry.register(tool)

    @staticmethod
    def _role_to_model_key(role: str) -> Optional[str]:
        return {
            "Product Owner": "po",
            "Developer": "dev",
            "Code Reviewer": "cr",
            "QA Tester": "qa",
        }.get(role)

    def set_primary_model(self, model: str) -> None:
        """Set the configured primary model (project/config). Updates live model too."""
        name = str(model or "").strip()
        if not name:
            return
        self._role_primary_model = name
        self.model = name

    def sync_role_primary_model(self) -> str:
        """
        Align with project PRIMARY_MODELS so registry defaults (e.g. llama3:8b)
        never override a project-configured PO/Dev model after load/config update.
        """
        key = self._role_to_model_key(self.role)
        primary = ""
        if key:
            try:
                primary = str((getattr(state, "PRIMARY_MODELS", None) or {}).get(key) or "").strip()
            except Exception:
                primary = ""
        if primary:
            self.set_primary_model(primary)
            return primary
        current = str(self.model or getattr(self, "_role_primary_model", "") or "").strip()
        if current:
            self._role_primary_model = current
        return current

    def _ollama_timeout_sec(self) -> float:
        aux = getattr(self, "_aux_request_timeout_sec", None)
        if aux is not None:
            try:
                return max(5.0, float(aux))
            except (TypeError, ValueError):
                pass
        return float(get_workflow_settings().get("ollamaRequestTimeoutSec", 900))

    def _ollama_max_retries(self) -> int:
        return max(1, int(get_workflow_settings().get("ollamaMaxRetries", 4)))

    def _ollama_retry_delays(self) -> List[int]:
        ws = get_workflow_settings()
        raw = ws.get("ollamaRetryDelaySec")
        if isinstance(raw, list) and raw:
            return [max(0, int(d)) for d in raw]
        return [0, 2, 5, 10]

    def _empty_generation_timeout_sec(self) -> int:
        ws = get_workflow_settings()
        try:
            base = int(ws.get("ollamaEmptyGenerationTimeoutSec") or 90)
        except (TypeError, ValueError):
            base = 90
        if self.role == "Developer":
            phase_graph = getattr(self, "_dev_phase_graph", None)
            phase = str(getattr(phase_graph, "phase", "") or "").strip().lower()
            if phase in ("explore", ""):
                return min(60, max(15, base))
        return max(15, base)

    def _get_provider(self):
        from backend.services.llm_provider import build_provider, chat_config, get_chat_provider

        if getattr(self, "_use_cloud_provider", False):
            cfg = getattr(self, "_cloud_provider_config", None) or {}
            if cfg:
                timeout = self._ollama_timeout_sec()
                provider = build_provider(cfg)
                provider.timeout_sec = timeout
                self._provider = provider
                self._provider_host = str(cfg.get("baseUrl") or "")
                self._provider_timeout = timeout
                return self._provider

        timeout = self._ollama_timeout_sec()
        cfg = chat_config(override_url=self.ollama_url)
        host = str(cfg.get("baseUrl") or self.ollama_url or "")
        if (
            self._provider is None
            or self._provider_host != host
            or self._provider_timeout != timeout
        ):
            self._provider = get_chat_provider(override_url=self.ollama_url)
            self._provider.timeout_sec = timeout
            self._provider_host = host
            self._provider_timeout = timeout
        return self._provider

    def _provider_reachable(self) -> bool:
        try:
            health = self._get_provider().health()
            return bool(getattr(health, "ok", False))
        except Exception:
            return False

    def _outcome_for_failed_chat(self, err_type: str, err_detail: str) -> str:
        """SIMULATION_FALLBACK when unreachable or plan-outline chat cannot complete."""
        if not self._provider_reachable():
            return "SIMULATION_FALLBACK"
        from backend.services.sprint_service import PLANNING_OUTLINE_TASK_ID

        tid = str(state.ACTIVE_SPRINT_TASK_ID or "")
        outline_step = self.role == "Product Owner" and (
            tid == PLANNING_OUTLINE_TASK_ID or bool(getattr(self, "_plan_outline_no_tools", False))
        )
        if outline_step:
            model_missing = False
            try:
                health = self._get_provider().health()
                models = list(getattr(health, "models", None) or [])
                if models and str(self.model or "").strip():
                    from backend.services.plan_outline_preflight import model_present

                    model_missing = not model_present(str(self.model), models)
            except Exception:
                pass
            if model_missing or err_type in ("connection", "other", "timeout"):
                return "SIMULATION_FALLBACK"
        detail = (err_detail or err_type or "unknown error").strip()[:400]
        if detail in ("unavailable", "other") and err_type not in (None, "", "other"):
            detail = err_type
        return f"LLM_CALL_FAILED: {detail}"

    def _get_client(self):
        """Ollama SDK client when the chat provider is Ollama; otherwise the provider."""
        provider = self._get_provider()
        getter = getattr(provider, "_get_client", None)
        if callable(getter):
            return getter()
        return provider

    def _get_skills_context(self) -> str:
        if not self.assigned_skills:
            return ""

        from backend.services.prompt_budget import skills_context_max_chars

        skill_files = list(self.assigned_skills)
        task_id = state.ACTIVE_SPRINT_TASK_ID
        if task_id:
            task = find_task_by_id(task_id)
            if task:
                normalize_task(task)
                rec = [s for s in (task.get("recommendedSkillFiles") or []) if s]
                if rec:
                    allowed = set(self.assigned_skills)
                    skill_files = [s for s in rec if s in allowed]
                elif str(task.get("focusMode") or "whole") != "whole":
                    skill_files = list(self.assigned_skills)[:2]
                elif self.role in ("Code Reviewer", "QA Tester"):
                    skill_files = list(self.assigned_skills)

        if not skill_files:
            return ""

        from backend.services.prompt_profile import is_local_slm_profile

        if is_local_slm_profile():
            names = ", ".join(skill_files[:6])
            suffix = "…" if len(skill_files) > 6 else ""
            return f"\n=== ASSIGNED SKILLS (names only — no full skill text in local SLM mode) ===\n{names}{suffix}\n"

        max_chars = skills_context_max_chars(self._effective_num_ctx())
        if max_chars <= 0:
            return ""
        skills_context = "\n=== SPECIALIZED AGENT SKILLS ===\n"
        used = len(skills_context)
        truncated = False
        from backend.services.skills import resolve_skill_read_path

        for skill_file in skill_files:
            skill_path = resolve_skill_read_path(skill_file)
            if skill_path:
                try:
                    with open(skill_path, "r", encoding="utf-8") as f:
                        block = f"\n[Skill: {skill_file}]\n{f.read()}\n"
                    if used + len(block) > max_chars:
                        remaining = max_chars - used
                        if remaining > 100:
                            skills_context += block[: remaining - 30] + "\n...[skill truncated]\n"
                        truncated = True
                        break
                    skills_context += block
                    used += len(block)
                except Exception:
                    pass
        if truncated:
            skills_context += "\n[Additional skills omitted — context budget exceeded]\n"
        return skills_context

    def _build_system_content(self) -> str:
        base = self.system_prompt + self._get_skills_context()
        try:
            from backend.services.workspace_rules import load_workspace_rules_context

            rules = load_workspace_rules_context()
            if rules:
                base += rules
        except Exception:
            pass
        return base

    def _build_user_content(self, user_prompt: str) -> str:
        from backend import state

        project_id = state.CURRENT_PROJECT_ID or "default-proj"
        query = user_prompt
        prefer = ["fix_pattern", "step_lesson"]
        task_id = state.ACTIVE_SPRINT_TASK_ID
        if task_id:
            task = find_task_by_id(task_id)
            if task:
                title = str(task.get("title") or "")
                outcome = task.get("lastStepOutcome") if isinstance(task.get("lastStepOutcome"), dict) else {}
                stop = str(outcome.get("stopReason") or outcome.get("exitReason") or "")
                if title or stop:
                    query = f"{title}\n{stop}\n{user_prompt}"[:2000]
                if stop in (
                    "duplicate_tool",
                    "tool_failure_stop",
                    "step_timeout",
                    "plan_exhausted",
                    "max_iterations",
                ):
                    prefer = ["failure", "fix_pattern"]
        related_memories = []
        from backend.services.prompt_profile import (
            is_local_slm_profile,
            local_slm_sprint_preload_enabled,
        )

        core_block_text = ""
        ws_mem = get_workflow_settings()
        if self.role == "Developer" and ws_mem.get("enableDevCoreMemoryBlock", True):
            try:
                block = self.memory.get_core_block("Developer", project_id=project_id)
                if block and str(block.get("content") or "").strip():
                    core_block_text = (
                        "\n=== DEV CORE MEMORY ===\n"
                        + str(block["content"]).strip()
                        + "\n"
                    )
            except Exception:
                core_block_text = ""

        if not is_local_slm_profile():
            related_memories = self.memory.search(
                self.role,
                query,
                limit=3,
                project_id=project_id,
                include_all_agents=True,
                prefer_categories=prefer,
            )
        elif local_slm_sprint_preload_enabled():
            from backend.services.prompt_budget import LOCAL_SLM_MEMORY_CHARS

            related_memories = self.memory.search(
                self.role,
                query,
                limit=2,
                project_id=project_id,
                include_all_agents=True,
                prefer_categories=prefer,
            )
            trimmed = []
            for m in related_memories:
                if not isinstance(m, dict):
                    continue
                content = str(m.get("content") or "")
                if len(content) > LOCAL_SLM_MEMORY_CHARS:
                    content = content[: LOCAL_SLM_MEMORY_CHARS - 3] + "..."
                trimmed.append({**m, "content": content})
            related_memories = trimmed
        related_memories = [
            m
            for m in related_memories
            if isinstance(m, dict) and not _memory_is_noisy_for_prompt(m)
        ]
        min_mem = float(
            ws_mem.get("memoryMinScore") if ws_mem.get("memoryMinScore") is not None else 0.35
        )
        related_memories = [
            m
            for m in related_memories
            if float(m.get("score") or 0) >= min_mem
        ]
        self._last_memories_used = related_memories
        try:
            from backend.services.step_diagnostics import get_active_trace

            tr = get_active_trace()
            if tr:
                tr.record_memory_hits_used(related_memories)
        except Exception:
            pass
        memory_context = ""
        if related_memories:
            memory_context = "\n=== RELEVANT HISTORICAL MEMORIES ===\n" + "\n".join(
                [f"[{m['category']}] {m['content']}" for m in related_memories]
            )
        parts = [
            part
            for part in (core_block_text, memory_context, f"Task Detail:\n{user_prompt}")
            if part
        ]
        return "\n\n".join(parts)

    def _save_step_lesson(
        self,
        stop_reason: str,
        tools_used: set[str],
        result_snippet: str = "",
    ) -> None:
        ws = get_workflow_settings()
        if not ws.get("enableStepLessonMemory", True):
            return
        from backend.services.sprint_service import is_planning_task_id

        if is_planning_task_id(state.ACTIVE_SPRINT_TASK_ID):
            return
        from backend.services.step_lesson_memory import (
            format_step_lesson_text,
            should_persist_step_lesson,
        )

        if not should_persist_step_lesson(stop_reason, ws):
            return
        if looks_like_raw_tool_markup(str(result_snippet or "")):
            return
        try:
            project_id = state.CURRENT_PROJECT_ID or "default-proj"
            task_id = state.ACTIVE_SPRINT_TASK_ID
            files: List[str] = []
            if task_id:
                task = find_task_by_id(task_id)
                if task:
                    for f in task.get("files") or []:
                        if isinstance(f, dict) and f.get("path"):
                            files.append(str(f["path"]))
                        elif isinstance(f, str):
                            files.append(f)
            lesson = format_step_lesson_text(
                stop_reason,
                tools_used,
                result_snippet,
                files=files[:12],
                ws=ws,
            )
            if looks_like_raw_tool_markup(lesson):
                return
            self.memory.save_step_lesson(
                self.role,
                lesson=lesson,
                stop_reason=stop_reason or "",
                tools_used=sorted(tools_used),
                task_id=task_id,
                files=files[:12],
                project_id=project_id,
            )
        except Exception:
            pass

    def _append_observation_summary(
        self,
        messages: List[ChatMessage],
        batch: List[Tuple[str, Dict[str, Any], Any]],
    ) -> None:
        ws = get_workflow_settings()
        if not ws.get("enableObservationSummaries", True):
            return
        lines = ["=== OBSERVATION ==="]
        files_touched: List[str] = []
        hints: List[str] = []
        obs_cmd_cap = 400
        for tool_name, arguments, result in batch:
            ok = "ok" if getattr(result, "success", False) else "FAIL"
            if getattr(result, "duplicate_skip", False):
                ok = "skip"
            raw_out = str(getattr(result, "tool_output", "") or "")
            path = ""
            if isinstance(arguments, dict):
                path = str(arguments.get("path") or "")
            if tool_name == "read_file":
                from backend.services.tool_output_focus import read_file_observation_line

                lines.append(
                    f"- read_file: {ok} — {read_file_observation_line(path, raw_out)}"
                )
            else:
                cap = obs_cmd_cap if tool_name == "run_command" else 400
                if tool_name in (
                    "list_dir",
                    "grep",
                    "glob_file_search",
                    "search_code",
                    "semantic_search",
                ):
                    cap = max(cap, 400)
                out = raw_out.replace("\n", " ")[:cap]
                lines.append(f"- {tool_name}: {ok} — {out}")
            if path:
                files_touched.append(path)
            # Fold former per-tool system nudges into this one block.
            if getattr(result, "duplicate_skip", False):
                attempt = int(getattr(result, "duplicate_attempt", 0) or 0)
                if tool_name == "run_command":
                    hints.append(
                        "Command already succeeded this step — do not re-run; "
                        "run verification (lint/analyze/build) or update_board when AC are met."
                    )
                elif tool_name == "read_file":
                    hints.append(
                        "read_file duplicate skipped — use replayed content above or earlier messages; "
                        "call apply_patch next with verbatim old_text."
                    )
                else:
                    hints.append(
                        f"Already ran '{tool_name}' with identical args — use replayed output; do not repeat."
                    )
                if attempt >= 3:
                    hints.append(
                        "LOOP: You are retrying the same tool call repeatedly. "
                        "Stop this tool — use output already in context, edit files, or update_board."
                    )
                elif attempt == 2:
                    hints.append(
                        "Duplicate #2 — if you call the same tool again with these args, the step may hard-stop."
                    )
            elif not getattr(result, "success", False):
                hint = (
                    f"Tool '{tool_name}' failed — do not repeat the same arguments."
                )
                if tool_name == "apply_patch":
                    hint += (
                        " Call read_file on the same path, then retry with exact old_text "
                        "from that result (not preloaded context)."
                    )
                hints.append(hint)
            elif tool_name == "read_file" and path:
                path_lower = path.lower().replace("\\", "/")
                task = find_task_by_id(state.ACTIVE_SPRINT_TASK_ID or "") if state.ACTIVE_SPRINT_TASK_ID else None
                dep = _manifest_read_observation_hint(path_lower, task)
                if dep:
                    hints.append(f"read_file ok for '{path}'.{dep}")
                elif state.ACTIVE_SPRINT_AGENT == "Product Owner":
                    lane = get_task_lane(state.ACTIVE_SPRINT_TASK_ID or "") if state.ACTIVE_SPRINT_TASK_ID else ""
                    if lane == "Needs PO":
                        hints.append(
                            f"read_file ok for '{path}' — content is in the tool message above; "
                            "do NOT read again. Reply with clarification JSON + update_board → In Progress."
                        )
                    else:
                        hints.append(
                            f"read_file ok for '{path}' — use output above; "
                            "call update_board or add_backlog_tasks next."
                        )
                else:
                    hints.append(
                        f"read_file ok for '{path}' — apply_patch next with verbatim old_text."
                    )
            elif tool_name == "run_command":
                from backend.agents.tool_outcomes import parse_run_command_exit
                from backend.services.diagnostics_parser import parse_command_diagnostics

                llm_out = str(getattr(result, "tool_output", "") or "")
                exit_code, body = parse_run_command_exit(llm_out)
                command = str((arguments or {}).get("command") or "")
                diagnostics = parse_command_diagnostics(command, body or llm_out)
                if diagnostics:
                    try:
                        max_keep = int(ws.get("maxInCardLintFixes", 5))
                    except Exception:
                        max_keep = 5
                    hints.append(
                        f"Command returned {len(diagnostics)} problem(s) — fix at most "
                        f"{max_keep} highest-severity AC-relevant findings before re-running."
                    )
                elif exit_code is not None and exit_code > 0:
                    hints.append(
                        "Command non-zero exit — fix budgeted issues, then re-run once "
                        "(do not repeat without edits)."
                    )
                elif getattr(result, "success", False) and not getattr(result, "duplicate_skip", False):
                    hints.append(
                        f"Command '{command[:80]}' succeeded (exit 0) — do not run it again. "
                        "Run the next verification step from acceptance criteria "
                        "(project lint/analyze/build) or update_board when all AC are satisfied."
                    )
        if files_touched:
            lines.append("files touched: " + ", ".join(dict.fromkeys(files_touched)))
        for hint in dict.fromkeys(hints):
            lines.append(f"→ {hint}")
        messages.append({"role": "system", "content": "\n".join(lines)})

    def _append_tool_messages(
        self,
        messages: List[ChatMessage],
        tool_name: str,
        arguments: Dict[str, Any],
        tool_output: str,
        success: bool,
        *,
        duplicate_skip: bool = False,
        duplicate_attempt: int = 0,
        tool_call_id: Optional[str] = None,
        nudge_sink: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        from backend.services.llm_context import prepare_tool_output_parts

        if duplicate_skip and tool_name == "read_file":
            path = str(arguments.get("path") or "")
            from backend.workspace.files import step_file_read_output_for_replay

            step_body = step_file_read_output_for_replay(path)
            if step_body and step_body.strip() not in str(tool_output or ""):
                raw = str(tool_output or "").strip()
                if raw.startswith("[") and "\n\n" in raw:
                    header = raw.split("\n\n", 1)[0].strip()
                    tool_output = f"{header}\n\n{step_body}"
                else:
                    tool_output = step_body

        parts = prepare_tool_output_parts(
            tool_name,
            tool_output,
            path=str(arguments.get("path") or "") if tool_name == "read_file" else None,
        )
        stable_id = str(tool_call_id or "call_0")

        def _push_nudge(content: str) -> None:
            msg = {"role": "system", "content": content}
            if nudge_sink is not None:
                nudge_sink.append(msg)
            else:
                messages.append(msg)

        for idx, llm_output in enumerate(parts):
            tool_msg: Dict[str, Any] = {
                "role": "tool",
                "content": llm_output,
            }
            provider = self._get_provider()
            if provider.capabilities.native_tool_name:
                tool_msg["tool_name"] = tool_name
            else:
                tool_msg["tool_call_id"] = stable_id if idx == 0 else f"{stable_id}_part{idx}"
            messages.append(tool_msg)
        if len(parts) > 1:
            _push_nudge(
                f"Tool '{tool_name}' returned {len(parts)} message part(s) above "
                "(large output split like Cursor file chunks). Use all parts — do not re-run "
                "the same tool to recover this listing."
            )
        llm_output = parts[0] if parts else str(tool_output or "")
        # When observation summaries are on, nudges live in === OBSERVATION === only.
        ws = get_workflow_settings()
        if ws.get("enableObservationSummaries", True):
            if success and tool_name == "read_file":
                path = str(arguments.get("path") or "?")
                if state.ACTIVE_SPRINT_AGENT == "Product Owner":
                    lane = get_task_lane(state.ACTIVE_SPRINT_TASK_ID or "") if state.ACTIVE_SPRINT_TASK_ID else ""
                    task = find_task_by_id(state.ACTIVE_SPRINT_TASK_ID or "") if state.ACTIVE_SPRINT_TASK_ID else None
                    if lane == "Needs PO":
                        _push_nudge(
                            f"read_file('{path}') is complete — full content in the tool message above; "
                            "summary in === OBSERVATION === below. Do not read this path again. "
                            "Produce clarification JSON, then update_board → In Progress."
                        )
                    else:
                        from backend.services.tool_output_focus import is_dependency_manifest_path

                        if is_dependency_manifest_path(path.replace("\\", "/")):
                            _push_nudge(_read_file_followup_system_message(path, task=task))
            if duplicate_skip and duplicate_attempt >= 2:
                from backend.services.duplicate_tool_policy import (
                    _suggested_next_after_duplicate,
                )

                _push_nudge(
                    f"=== DUPLICATE TOOL LOOP (call #{duplicate_attempt}) ===\n"
                    f"Do NOT invoke '{tool_name}' again with the same arguments. "
                    f"Full output is in the tool message(s) above and === OBSERVATION ===.\n"
                    f"NEXT: {_suggested_next_after_duplicate(tool_name, arguments)}"
                )
            elif duplicate_skip and tool_name == "read_file":
                path = str(arguments.get("path") or "?")
                _push_nudge(
                    f"read_file('{path}') duplicate skipped — full file content is in the "
                    "tool message above (same as the first read this step). "
                    "Do not read again; call apply_patch with verbatim old_text from that output."
                )
            return
        if duplicate_skip:
            _push_nudge(
                f"Already ran '{tool_name}' with identical args — use prior output; "
                "change approach or edit files. Do not repeat the same command."
            )
            return
        if not success:
            _push_nudge(
                f"Tool '{tool_name}' failed: {llm_output[:300]}. "
                "Do not repeat the same arguments. Try a different path, "
                "command, or approach to achieve the task."
                + (
                    " apply_patch failed — call read_file on the same path, "
                    "then retry with exact old_text from that result. Never use "
                    "analyze output or pre-loaded context."
                    if tool_name == "apply_patch"
                    else ""
                )
            )
        elif tool_name == "read_file":
            path = str(arguments.get("path") or "?")
            task = find_task_by_id(state.ACTIVE_SPRINT_TASK_ID or "") if state.ACTIVE_SPRINT_TASK_ID else None
            _push_nudge(_read_file_followup_system_message(path, task=task))
        elif tool_name == "run_command":
            exit_code, body = parse_run_command_exit(llm_output)
            command = str(arguments.get("command") or "")
            diagnostics = parse_command_diagnostics(command, body or llm_output)
            if diagnostics:
                try:
                    max_keep = int(get_workflow_settings().get("maxInCardLintFixes", 5))
                except Exception:
                    max_keep = 5
                _push_nudge(
                    f"Command returned {len(diagnostics)} problem(s). "
                    f"Fix at most {max_keep} highest-severity findings relevant to this "
                    "card's AC (in-card lint budget) with apply_patch/write_file before "
                    "re-running. Do not clear the whole project on this card — leftover "
                    "lint is split to related Backlog cards automatically."
                )
            elif exit_code is not None and exit_code > 0:
                _push_nudge(
                    "Command completed with findings (non-zero exit). "
                    "Fix budgeted issues with apply_patch/write_file, then re-run "
                    "the lint command once. Do not repeat the same command without making changes."
                )
            elif success and exit_code == 0 and not diagnostics:
                command = str(arguments.get("command") or "")
                _push_nudge(
                    f"Command succeeded: {command[:120]}. Do not run the same command again. "
                    "Proceed to verification (lint/analyze/build) for remaining acceptance criteria, "
                    "or update_board when the card is complete."
                )

    def _inject_ac_progress_after_write(self, messages: List[ChatMessage], task_id: Optional[str]) -> None:
        if not task_id:
            return
        try:
            from backend.services.step_diagnostics import build_card_work_snapshot

            snap = build_card_work_snapshot(task_id=task_id) or {}
            remaining = snap.get("remainingAcceptance") or snap.get("acceptanceRemaining")
            files = snap.get("files") or snap.get("filesTouched") or []
            ac_lines = []
            task = find_task_by_id(task_id)
            if task:
                for c in (task.get("acceptanceCriteria") or [])[:6]:
                    ac_lines.append(f"- {c}")
            block = ["=== PERCEIVE (after write) ===", "Re-check remaining work before more tools."]
            if ac_lines:
                block.append("Acceptance criteria:")
                block.extend(ac_lines)
            if remaining:
                block.append(f"Remaining: {str(remaining)[:400]}")
            if files:
                block.append(
                    "Files on card: "
                    + ", ".join(str(f) for f in (files if isinstance(files, list) else [])[:8])
                )
            messages.append({"role": "system", "content": "\n".join(block)})
        except Exception:
            pass

    def _num_ctx_ceiling(self) -> int:
        if getattr(self, "_plan_outline_no_tools", False):
            from backend.services.workflow_settings import resolve_plan_outline_num_ctx

            return resolve_plan_outline_num_ctx()
        from backend.services.prompt_budget import resolve_ollama_num_ctx

        return resolve_ollama_num_ctx(self.role)

    def _ensure_packed_num_ctx(
        self,
        messages: Sequence[ChatMessage],
        *,
        tools: Optional[Sequence[Dict[str, Any]]] = None,
    ) -> None:
        if getattr(self, "_plan_outline_no_tools", False):
            tools = None
        if self._step_num_ctx is not None:
            return
        from backend.services.agent_efficiency import dev_num_predict_default
        from backend.services.llm_context import estimate_messages_chars, prune_messages_if_needed
        from backend.services.prompt_budget import (
            GENERATION_RESERVE_TOKENS,
            packed_prompt_num_ctx,
            prompt_fills_ctx_window,
        )

        as_dicts: list = []
        for msg in messages:
            if isinstance(msg, dict):
                as_dicts.append(dict(msg))
            else:
                as_dicts.append({"content": str(getattr(msg, "content", "") or "")})
        ceiling = self._num_ctx_ceiling()
        num_predict = int(getattr(self, "_step_num_predict", 0) or 0)
        if self.role == "Developer" and num_predict <= 0:
            num_predict = dev_num_predict_default()
        reserve = GENERATION_RESERVE_TOKENS + num_predict
        if prompt_fills_ctx_window(as_dicts, ceiling, tools=tools, reserve_tokens=reserve):
            before = estimate_messages_chars(as_dicts)
            prune_messages_if_needed(as_dicts, force_threshold_pct=35.0)
            after = estimate_messages_chars(as_dicts)
            if after < before:
                try:
                    from backend.services.step_diagnostics import log_event

                    log_event(
                        "context_trimmed",
                        f"chars {before}->{after} reserve={reserve}",
                    )
                except Exception:
                    pass
        self._step_num_ctx = packed_prompt_num_ctx(
            as_dicts,
            ceiling,
            tools=tools,
            num_predict=num_predict,
        )

    def _effective_num_ctx(self) -> int:
        from backend.services.prompt_budget import initial_ollama_num_ctx

        ceiling = self._num_ctx_ceiling()
        if self._step_num_ctx is None:
            ws = get_workflow_settings()
            if ws.get("ollamaNumCtxAdaptive"):
                return min(ceiling, initial_ollama_num_ctx(self.role))
            return ceiling
        return min(ceiling, self._step_num_ctx)

    def _bump_num_ctx_on_overflow(self) -> bool:
        from backend.services.prompt_budget import bump_ollama_num_ctx

        ws = get_workflow_settings()
        ceiling = self._num_ctx_ceiling()
        current = self._effective_num_ctx()
        try:
            step = int(ws.get("ollamaNumCtxAdaptiveStep") or 8192)
        except (TypeError, ValueError):
            step = 8192
        nxt = bump_ollama_num_ctx(current, ceiling, step=step)
        if nxt is None:
            return False
        self._step_num_ctx = nxt
        return True

    def _log_num_ctx_clamp_once(self) -> None:
        if getattr(self, "_logged_ctx_clamp", False):
            return
        self._logged_ctx_clamp = True
        try:
            from backend.services.prompt_budget import describe_num_ctx_clamp
            from backend.services.workflow_settings import (
                plan_outline_num_ctx_cap,
                resolve_plan_outline_num_ctx,
            )

            if getattr(self, "_plan_outline_no_tools", False):
                ws = get_workflow_settings()
                requested = plan_outline_num_ctx_cap(ws)
                effective = resolve_plan_outline_num_ctx(ws)
                fit = describe_num_ctx_clamp(
                    self.role,
                    effective=effective,
                    settings={**ws, "ollamaNumCtxAuto": False},
                )
                fit = {
                    **fit,
                    "requested": requested,
                    "effective": effective,
                    "clamped": effective < requested,
                    "atFloor": effective < requested,
                    "label": (
                        f"num_ctx {requested} → {effective} (VRAM)"
                        if effective < requested
                        else f"num_ctx {effective}"
                    ),
                }
            else:
                fit = describe_num_ctx_clamp(self.role, effective=self._effective_num_ctx())
        except Exception:
            return
        if not fit.get("clamped"):
            return
        add_system_log(self.role, "info", str(fit.get("label") or ""))
        if fit.get("atFloor"):
            if getattr(self, "_plan_outline_no_tools", False):
                add_system_log(
                    self.role,
                    "info",
                    "Context auto-sized for markdown plan outline (VRAM fit). "
                    "Adjust planOutlineNumCtx or disable ollamaNumCtxAuto to tune load time.",
                )
            else:
                add_system_log(
                    self.role,
                    "warning",
                    "VRAM clamp is at the 4096-token floor — this context cannot hold a "
                    "tool-using agent. Use a smaller model, more VRAM, or expect truncated steps.",
                )

    def _generation_was_length_truncated(self) -> bool:
        usage = getattr(self, "_last_token_usage", None) or {}
        done = str(usage.get("doneReason") or "").lower()
        if done not in ("length", "max_tokens"):
            return False
        try:
            prompt_tokens = int(usage.get("promptTokens") or 0)
            eval_tokens = int(usage.get("evalTokens") or 0)
            num_ctx = int(usage.get("numCtx") or self._effective_num_ctx() or 0)
        except (TypeError, ValueError):
            return True
        if num_ctx <= 0:
            return True
        return eval_tokens < 64 or prompt_tokens >= max(1, num_ctx - 256)

    def _retry_on_length_truncation(self, messages: Sequence[ChatMessage]) -> bool:
        """Bump ctx or prune when generation hit the window, even if adaptive is off."""
        if getattr(self, "_length_ctx_retried", False):
            return False
        if not self._generation_was_length_truncated():
            return False
        self._length_ctx_retried = True
        if self._bump_num_ctx_on_overflow():
            add_system_log(
                self.role,
                "info",
                f"Generation truncated (doneReason=length) — increasing num_ctx to "
                f"{self._effective_num_ctx()} and retrying",
            )
            return True
        try:
            from backend.services.llm_context import prune_messages_if_needed

            before = len(messages)
            prune_messages_if_needed(messages, force_threshold_pct=35.0)  # type: ignore[arg-type]
            if len(messages) < before:
                add_system_log(
                    self.role,
                    "warning",
                    "Generation truncated at the context ceiling — pruned the prompt and retrying",
                )
                return True
        except Exception:
            return False
        add_system_log(
            self.role,
            "warning",
            "Generation truncated at num_ctx ceiling with no room to bump or prune.",
        )
        return False

    def _pivot_truncation_without_tools(
        self,
        messages: List[Dict[str, Any]],
        *,
        task_id: Optional[str],
    ) -> None:
        """After a length-truncated text-only turn, force tool mode with a small num_predict."""
        if getattr(self, "_truncation_pivot_applied", False):
            return
        self._truncation_pivot_applied = True
        from backend.services.agent_efficiency import truncation_pivot_num_predict
        from backend.services.step_diagnostics import log_event

        ws = get_workflow_settings()
        self._forced_tool_mode = True
        self._step_num_predict = truncation_pivot_num_predict(ws)
        log_event("truncation_pivot", f"num_predict={self._step_num_predict}")
        target = self._resolve_text_reject_target_path(task_id)
        if task_id:
            self._maybe_switch_backup_on_text_reject(
                task_id=task_id,
                plan_n=0,
                text_n=1,
                reason="truncation without tool calls",
                content="",
            )
        hint = (
            "=== TRUNCATION PIVOT ===\n"
            "Last reply hit the generation limit with no tool calls. "
            "Next message MUST be native tool_calls only (apply_patch or write_file"
            + (f" on `{target}`" if target else "")
            + "). Do not write plans or essays.\n"
        )
        messages.append({"role": "system", "content": hint})

    def _chat_options(self) -> Dict[str, Any]:
        from backend.services.agent_efficiency import effective_keep_alive
        from backend.services.sampling import sampling_options_for_role

        ws = get_workflow_settings()
        opts: Dict[str, Any] = dict(sampling_options_for_role(self.role, ws=ws))
        opts["num_ctx"] = self._effective_num_ctx()
        self._log_num_ctx_clamp_once()
        provider = self._get_provider()
        keep_alive = effective_keep_alive(ws)
        if keep_alive and provider.capabilities.keep_alive:
            opts["keep_alive"] = str(keep_alive)
        if getattr(provider, "provider_id", None) == "ollama":
            from backend.services.workflow_settings import resolve_ollama_think

            opts["think"] = resolve_ollama_think(
                self.role,
                plan_outline_no_tools=bool(getattr(self, "_plan_outline_no_tools", False)),
                plan_outline_phase=getattr(self, "_plan_outline_phase", None),
                ws=ws,
            )
            try:
                num_keep = int(ws.get("ollamaNumKeep") or 4096)
            except (TypeError, ValueError):
                num_keep = 4096
            if num_keep > 0:
                opts["num_keep"] = min(num_keep, int(opts.get("num_ctx") or num_keep))
        if self.role == "Product Owner":
            cap = getattr(self, "_step_num_predict", None)
            if cap is not None:
                opts["num_predict"] = int(cap)
            elif "num_predict" not in opts:
                from backend.services.po_clarification import PO_NUM_PREDICT_DEFAULT

                opts["num_predict"] = int(PO_NUM_PREDICT_DEFAULT)
        elif self.role == "Developer":
            cap = getattr(self, "_step_num_predict", None)
            if cap is not None:
                opts["num_predict"] = int(cap)
            elif getattr(self, "_aux_num_predict_cap", None) is not None:
                opts["num_predict"] = int(getattr(self, "_aux_num_predict_cap"))
            elif "num_predict" not in opts:
                from backend.services.agent_efficiency import dev_num_predict_default

                opts["num_predict"] = dev_num_predict_default(ws)
        self._record_sampling_snapshot(opts, provider)
        return opts

    def _record_sampling_snapshot(self, opts: Dict[str, Any], provider: Any = None) -> None:
        try:
            from backend.services.step_diagnostics import record_sampling_snapshot

            if provider is None:
                provider = self._get_provider()
            snap: Dict[str, Any] = {
                "model": self.model,
                "provider": getattr(provider, "provider_id", None),
                "temperature": opts.get("temperature"),
                "top_p": opts.get("top_p"),
                "repeat_penalty": opts.get("repeat_penalty"),
                "num_predict": opts.get("num_predict", getattr(self, "_step_num_predict", None)),
                "num_ctx": opts.get("num_ctx"),
                "keep_alive": opts.get("keep_alive"),
                "think": opts.get("think"),
            }
            record_sampling_snapshot(snap)
        except Exception:
            pass

    def _maybe_finish_po_clarification(
        self,
        task_id: str,
        content: str,
        tools_used: set,
    ) -> Optional[str]:
        """Apply Needs PO JSON and stop the step if the card left Needs PO."""
        from backend.agents.task_context import get_task_lane
        from backend.services.po_clarification import complete_needs_po_clarification

        ok, msg = complete_needs_po_clarification(task_id, text=content or "")
        try:
            from backend.services.step_diagnostics import record_po_json_applied

            record_po_json_applied(bool(ok))
        except Exception:
            pass
        lane = get_task_lane(task_id) or ""
        if lane in ("In Progress", "Refinement") or (ok and lane != "Needs PO"):
            add_system_log(self.role, "info", f"Step exit: po_clarified {msg}")
            self._finish_run(status="completed")
            return content or msg
        if "update_board" in tools_used and lane != "Needs PO":
            add_system_log(self.role, "info", f"Step exit: po_clarified {msg}")
            self._finish_run(status="completed")
            return content or msg
        return None

    @staticmethod
    def _is_context_overflow_error(error: str) -> bool:
        lower = error.lower()
        return (
            "exceed_context" in lower
            or "context size" in lower
            or "exceed_context_size" in lower
        )

    @staticmethod
    def _classify_ollama_error(error: str) -> str:
        if ScrumAgent._is_context_overflow_error(error):
            return "context_overflow"
        lower = error.lower()
        if "cancelled" in lower:
            return "cancelled"
        if "empty generation" in lower:
            return "empty_generation_timeout"
        if "generation aborted" in lower or "without tool calls" in lower:
            return "runaway_generation"
        if "timeout" in lower or "timed out" in lower:
            return "timeout"
        if any(
            k in lower
            for k in ("connection", "refused", "unreachable", "connect", "client has been closed")
        ):
            return "connection"
        if is_invalid_tool_json_error(error):
            return "invalid_tool_json"
        return "other"

    def _log_chat_attempt(
        self,
        iteration: int,
        *,
        attempt: int,
        duration_ms: int,
        error: Optional[str],
        error_type: Optional[str],
        phase: str = "",
    ) -> None:
        """Record one provider.chat try so retries are not folded into a single 90s line."""
        from backend.services.step_diagnostics import log_ollama_call

        log_ollama_call(
            iteration,
            duration_ms=duration_ms,
            error=(error or "")[:200] if error else None,
            error_type=error_type,
            attempt=attempt,
            phase=phase or None,
        )
        self._chat_attempts_logged = True

    def _context_overflow_message(self) -> str:
        num_ctx = self._effective_num_ctx()
        ceiling = self._num_ctx_ceiling()
        extra = ""
        if get_workflow_settings().get("ollamaNumCtxAdaptive") and num_ctx >= ceiling:
            extra = " Adaptive context is already at the configured ceiling."
        return (
            f"Request exceeded Ollama context (num_ctx={num_ctx}, ceiling={ceiling}).{extra} "
            "Increase Ollama context size in Workflow settings, or shorten the project brief / remove assigned skills."
        )

    def _single_chat_attempt(
        self,
        provider,
        messages: Sequence[ChatMessage],
        *,
        stream: bool,
        tools: Optional[Sequence[Dict[str, Any]]],
        iteration: int,
        task_id: Optional[str],
        agent_id: str,
        run_id: Optional[str],
        tool_names: List[str],
    ) -> Tuple[Optional[Any], Optional[str], Optional[str], int]:
        """Returns (result, error, error_type, duration_ms)."""
        from backend.services.llm_debug_log import append_llm_log_entry, complete_llm_log_entry

        started = time.time()
        pending_entry = None
        if not stream:
            pending_entry = append_llm_log_entry(
                agent=self.role,
                agent_id=agent_id,
                task_id=task_id,
                run_id=run_id,
                model=self.model,
                iteration=iteration,
                request_messages=messages,
                tool_names=tool_names,
                memories_used=getattr(self, "_last_memories_used", None),
                decisions_included=getattr(self, "_decisions_in_prompt", None),
                prompt_unchanged_inject=getattr(self, "_prompt_unchanged_inject", False),
                prompt_section=getattr(self, "_current_prompt_section", None),
                status="running",
            )
        try:
            chat_opts = self._chat_options()
            self._ensure_packed_num_ctx(messages, tools=tools)
            chat_opts = self._chat_options()
            empty_timeout = self._empty_generation_timeout_sec()
            flowing_timeout = max(empty_timeout, int(self._ollama_timeout_sec()))
            import inspect
            from backend.services.llm_provider import ChatResult, consume_chat_stream

            raw = provider.chat(
                self.model,
                list(messages),
                tools=tools,
                stream=True,
                options=chat_opts,
            )
            if stream:
                result = raw
            elif isinstance(raw, ChatResult):
                result = raw
            elif inspect.isgenerator(raw):
                from backend import state as _state
                from backend.services.agent_efficiency import dev_eval_timeout_sec

                eval_timeout = (
                    dev_eval_timeout_sec() if self.role == "Developer" else None
                )
                update_run(clear_streaming_text=True, clear_streaming_thinking_text=True)

                def _on_token(piece: str) -> None:
                    append_streaming_text(piece)

                def _on_thinking(piece: str) -> None:
                    append_streaming_thinking(piece)

                stream_preview = self.role in ("Developer", "Product Owner")
                try:
                    result = consume_chat_stream(
                        raw,
                        empty_timeout_sec=max(15, empty_timeout),
                        flowing_timeout_sec=max(15, flowing_timeout),
                        eval_timeout_sec=eval_timeout,
                        cancel_check=lambda: bool(
                            getattr(_state, "SPRINT_CANCEL", False)
                            or getattr(_state, "DEV_STEP_INTERRUPTED", False)
                        ),
                        on_token=_on_token if stream_preview else None,
                        on_thinking=_on_thinking if stream_preview else None,
                    )
                except Exception as stream_exc:
                    from backend.services.llm_provider import RunawayGenerationAborted

                    if isinstance(stream_exc, RunawayGenerationAborted):
                        try:
                            from backend.services.step_diagnostics import log_event

                            log_event(
                                "runaway_generation_aborted",
                                str(stream_exc)[:200],
                            )
                        except Exception:
                            pass
                    raise
            else:
                result = raw
            duration_ms = int((time.time() - started) * 1000)
            prompt_tokens = eval_tokens = total_tokens = 0
            tokens_reported = False
            if not stream and result is not None:
                from backend.services.agent_usage import extract_ollama_token_counts

                prompt_tokens, eval_tokens, total_tokens, tokens_reported = extract_ollama_token_counts(
                    result
                )
                from backend.services.agent_usage import extract_ollama_generation_meta

                meta = extract_ollama_generation_meta(result)
                self._last_token_usage = {
                    "promptTokens": prompt_tokens,
                    "evalTokens": eval_tokens,
                    "totalTokens": total_tokens,
                    "tokensReported": tokens_reported,
                    "numPredict": chat_opts.get("num_predict"),
                    "numCtx": chat_opts.get("num_ctx"),
                    "doneReason": meta.get("doneReason"),
                    "promptEvalMs": meta.get("promptEvalMs"),
                    "evalMs": meta.get("evalMs"),
                }
                msg = result.message
                tool_calls = []
                if msg.tool_calls:
                    for tc in msg.tool_calls:
                        tool_calls.append(
                            {
                                "id": getattr(tc, "id", None),
                                "name": tc.function.name,
                                "arguments": tc.function.arguments,
                            }
                        )
                complete_llm_log_entry(
                    pending_entry["id"],
                    response_content=(msg.content or "") if msg else "",
                    response_tool_calls=tool_calls,
                    duration_ms=duration_ms,
                    prompt_tokens=prompt_tokens,
                    eval_tokens=eval_tokens,
                    total_tokens=total_tokens,
                    tokens_reported=tokens_reported,
                )
            return result, None, None, duration_ms
        except Exception as exc:
            last_error = str(exc)
            error_type = self._classify_ollama_error(last_error)
            duration_ms = int((time.time() - started) * 1000)
            if pending_entry is not None:
                complete_llm_log_entry(
                    pending_entry["id"],
                    duration_ms=duration_ms,
                    error=last_error,
                    error_type=error_type,
                )
            else:
                append_llm_log_entry(
                    agent=self.role,
                    agent_id=agent_id,
                    task_id=task_id,
                    run_id=run_id,
                    model=self.model,
                    iteration=iteration,
                    request_messages=messages,
                    tool_names=tool_names,
                    duration_ms=duration_ms,
                    error=last_error,
                    error_type=error_type,
                    memories_used=getattr(self, "_last_memories_used", None),
                    decisions_included=getattr(self, "_decisions_in_prompt", None),
                    prompt_unchanged_inject=getattr(self, "_prompt_unchanged_inject", False),
                    prompt_section=getattr(self, "_current_prompt_section", None),
                    status="failed",
                )
            return None, last_error, error_type, duration_ms

    def _chat(
        self,
        messages: Sequence[ChatMessage],
        *,
        stream: bool = False,
        tools: Optional[Sequence[Dict[str, Any]]] = None,
        iteration: int = 0,
        task_id: Optional[str] = None,
        agent_id: Optional[str] = None,
    ):
        from backend.agents.registry import AGENT_MAP

        provider = self._get_provider()
        max_retries = self._ollama_max_retries()
        delays = self._ollama_retry_delays()
        while len(delays) < max_retries:
            delays.append(delays[-1] if delays else 0)
        delays = delays[:max_retries]

        if agent_id is None:
            agent_id = next((aid for aid, a in AGENT_MAP.items() if a is self), "dev")
        tid = task_id or state.ACTIVE_SPRINT_TASK_ID
        active_run = get_active_run()
        run_id = active_run.run_id if active_run else None
        tool_names = [n for n in (t.get("function", {}).get("name") for t in (tools or []) if isinstance(t, dict)) if n]

        last_error: Optional[str] = None
        last_error_type: Optional[str] = None
        timeout_sec = int(self._ollama_timeout_sec())
        self._chat_attempts_logged = False
        empty_timeout_sec = self._empty_generation_timeout_sec()

        def _run_attempts(attempt_delays: List[int], *, phase: str) -> Optional[Any]:
            nonlocal last_error, last_error_type
            from backend.services.workflow_settings import get_workflow_settings as _get_ws

            runaway_cap = max(1, int(_get_ws().get("runawayAbortCapPerStep", 2)))
            if int(getattr(self, "_runaway_abort_count", 0) or 0) >= runaway_cap:
                return None
            total = len(attempt_delays)
            for idx, delay in enumerate(attempt_delays):
                if delay:
                    time.sleep(delay)
                from backend import state as _state

                if getattr(_state, "SPRINT_CANCEL", False) or getattr(
                    _state, "DEV_STEP_INTERRUPTED", False
                ):
                    self._last_chat_error = "Sprint step cancelled"
                    self._last_chat_error_type = "cancelled"
                    return None
                attempt_num = idx + 1
                while True:
                    result, err, err_type, duration_ms = self._single_chat_attempt(
                        provider,
                        messages,
                        stream=stream,
                        tools=tools,
                        iteration=iteration,
                        task_id=tid,
                        agent_id=agent_id or "dev",
                        run_id=run_id,
                        tool_names=tool_names,
                    )
                    if result is not None:
                        self._last_chat_error = None
                        self._last_chat_error_type = None
                        if self._retry_on_length_truncation(messages):
                            continue
                        return result
                    last_error = err
                    last_error_type = err_type
                    if is_invalid_tool_json_error(last_error or ""):
                        tool_name = parse_tool_name_from_invalid_json_error(last_error or "")
                        defaults = (
                            default_arguments_for_tool_recovery(tool_name or "")
                            if tool_name
                            else None
                        )
                        if defaults is not None:
                            if self._retry_on_length_truncation(messages):
                                continue
                            from backend.services.step_diagnostics import log_event

                            log_event(
                                "tool_json_recovered",
                                f"{tool_name} with default args after invalid JSON",
                            )
                            add_system_log(
                                self.role,
                                "warning",
                                f"Recovered truncated tool JSON for {tool_name} — using default args",
                            )
                            return synthetic_tool_call_chat_result(tool_name, defaults)
                        if tool_name in ("apply_patch", "write_file") and int(
                            getattr(self, "_truncated_tool_json_retries", 0) or 0
                        ) < 1:
                            self._truncated_tool_json_retries = 1
                            ws_pred = get_workflow_settings()
                            base_pred = int(
                                ws_pred.get("devNumPredictDefault")
                                or ws_pred.get("forcedToolNumPredict")
                                or 2048
                            )
                            self._step_num_predict = max(
                                int(getattr(self, "_step_num_predict", 0) or 0),
                                max(3072, base_pred),
                            )
                            messages.append(
                                {
                                    "role": "system",
                                    "content": (
                                        "Your previous tool call JSON was truncated (output limit). "
                                        "Retry with a smaller change: for apply_patch use one hunk "
                                        "of about 10–30 lines around the edit, not the whole file."
                                    ),
                                }
                            )
                            from backend.services.step_diagnostics import log_event

                            log_event(
                                "tool_json_truncation_retry",
                                f"{tool_name} bump num_predict={self._step_num_predict}",
                            )
                            continue
                        self._log_chat_attempt(
                            iteration,
                            attempt=attempt_num,
                            duration_ms=duration_ms,
                            error=err,
                            error_type=err_type,
                            phase=phase,
                        )
                        add_system_log(
                            self.role,
                            "warning",
                            f"Unrecoverable truncated tool JSON for {tool_name or 'unknown tool'} — not retrying",
                        )
                        self._last_chat_error = err
                        self._last_chat_error_type = "invalid_tool_json"
                        last_error = err
                        last_error_type = "invalid_tool_json"
                        return None
                    self._log_chat_attempt(
                        iteration,
                        attempt=attempt_num,
                        duration_ms=duration_ms,
                        error=err,
                        error_type=err_type,
                        phase=phase,
                    )
                    if err_type in ("timeout", "empty_generation_timeout", "runaway_generation"):
                        from backend.services.agent_efficiency import dev_eval_timeout_sec
                        from backend.services.workflow_settings import get_workflow_settings as _get_ws

                        _ws = _get_ws()
                        waited = timeout_sec if err_type == "timeout" else empty_timeout_sec
                        if err_type == "runaway_generation":
                            self._runaway_abort_count = int(
                                getattr(self, "_runaway_abort_count", 0) or 0
                            ) + 1
                            cap = max(1, int(_ws.get("runawayAbortCapPerStep", 2)))
                            waited = int(dev_eval_timeout_sec(_ws))
                        add_system_log(
                            self.role,
                            "warning",
                            f"Ollama {err_type} after {waited}s — not retrying "
                            "(model may still be generating).",
                        )
                        self._last_chat_error = err
                        self._last_chat_error_type = err_type
                        if err_type == "runaway_generation":
                            cap = max(1, int(_ws.get("runawayAbortCapPerStep", 2)))
                            if self._runaway_abort_count >= cap:
                                add_system_log(
                                    self.role,
                                    "warning",
                                    f"Runaway generation cap reached ({self._runaway_abort_count}/{cap}) "
                                    "— skipping further Ollama retries this step.",
                                )
                        return None
                    if err_type == "context_overflow":
                        if self._bump_num_ctx_on_overflow():
                            add_system_log(
                                self.role,
                                "info",
                                f"Context overflow — increasing num_ctx to {self._effective_num_ctx()} and retrying",
                            )
                            continue
                        overflow_msg = self._context_overflow_message()
                        add_system_log(self.role, "error", overflow_msg)
                        self._last_chat_error = err
                        self._last_chat_error_type = err_type
                        return None
                    break
                reason = err_type or "error"
                if err_type == "timeout":
                    detail = f"timeout after {timeout_sec}s"
                else:
                    detail = (err or "unknown")[:120]
                prefix = f"Ollama {phase} attempt {attempt_num}/{total} failed ({reason}"
                add_system_log(self.role, "warning", f"{prefix}: {detail})")
            return None

        result = _run_attempts(delays, phase="")
        if result is not None:
            return result

        ws = get_workflow_settings()
        runaway_cap = max(1, int(ws.get("runawayAbortCapPerStep", 2)))
        runaway_capped = (
            last_error_type == "runaway_generation"
            and int(getattr(self, "_runaway_abort_count", 0) or 0) >= runaway_cap
        )
        if (
            last_error_type
            not in (
                "context_overflow",
                "timeout",
                "empty_generation_timeout",
                "runaway_generation",
                "invalid_tool_json",
            )
            and ws.get("ollamaCooldownRetryEnabled", True)
            and not runaway_capped
        ):
            cooldown = max(0, int(ws.get("ollamaCooldownRetrySec", 15)))
            extra_attempts = max(0, int(ws.get("ollamaCooldownRetryAttempts", 2)))
            if extra_attempts > 0:
                add_system_log(
                    self.role,
                    "info",
                    f"Ollama cooldown retry in {cooldown}s ({extra_attempts} more attempt(s))…",
                )
                if cooldown:
                    time.sleep(cooldown)
                extra_delays = [0] * extra_attempts
                result = _run_attempts(extra_delays, phase="cooldown")
                if result is not None:
                    return result

        self._last_chat_error = last_error or last_error_type or "chat returned no response"
        self._last_chat_error_type = last_error_type or "other"
        summary = self._last_chat_error
        try:
            ctx = self._effective_num_ctx()
        except Exception:
            ctx = "?"
        add_system_log(
            self.role,
            "warning",
            f"All Ollama attempts failed ({provider.base_url}) model={self.model} num_ctx={ctx} — "
            f"last error ({self._last_chat_error_type}): {str(summary)[:200]}",
        )
        return None

    @staticmethod
    def _is_safety_refusal(content: str) -> bool:
        lower = str(content or "").strip().lower()
        if not lower:
            return False
        return (
            "can't assist" in lower
            or "cannot assist" in lower
            or ("i'm sorry" in lower and "assist" in lower)
            or ("as an ai" in lower and ("can't" in lower or "cannot" in lower))
        )

    def _sync_patch_write_overwrite_paths(self, task_id: Optional[str]) -> None:
        from backend.services.patch_recovery import compute_write_overwrite_allowed_paths

        live = find_task_by_id(task_id) if task_id else None
        pending = getattr(self, "_patch_recovery_paths", None) or set()
        escalated = getattr(self, "_patch_write_escalated_paths", None) or set()
        allowed = compute_write_overwrite_allowed_paths(pending, escalated, live)
        self._patch_write_overwrite_paths = allowed

    def _recovery_read_path_allowed(
        self,
        tool_name: str,
        arguments: Optional[Dict[str, Any]],
        *,
        task_id: Optional[str],
    ) -> bool:
        if tool_name != "read_file":
            return False
        from backend.services.patch_recovery import normalize_recovery_path

        path = normalize_recovery_path(str((arguments or {}).get("path") or ""))
        if not path:
            return False
        pending = {
            normalize_recovery_path(p)
            for p in (getattr(self, "_patch_recovery_paths", None) or set())
            if normalize_recovery_path(p)
        }
        if path in pending:
            return True
        graph = getattr(self, "_dev_phase_graph", None)
        if not graph or not getattr(graph, "forced_patch", False):
            return False
        live = find_task_by_id(task_id) if task_id else None
        if not live:
            return False
        try:
            from backend.services.file_blocker import resolve_dev_edit_target_path

            target = normalize_recovery_path(resolve_dev_edit_target_path(live) or "")
            return bool(target and target == path)
        except Exception:
            return False

    def _switch_dev_backup_model(
        self,
        *,
        task_id: Optional[str],
        plan_n: int,
        text_n: int,
        reason: str,
        log_label: str,
    ) -> bool:
        if self.role != "Developer" or getattr(self, "_mid_step_backup_switched", False):
            return False
        try:
            from backend.services.backup_model import (
                arm_backup_for_agent,
                backup_model,
                primary_model,
            )
            from backend.services.step_diagnostics import log_event

            board_task = find_task_by_id(task_id) if task_id else None
            if not board_task:
                return False
            backup = backup_model("dev")
            primary = primary_model("dev")
            if not backup or backup == primary or backup == str(self.model or ""):
                self._note_backup_switch_outcome("skipped:no_backup")
                return False
            from backend.services.backup_model import dev_backup_model_allowed

            allowed, block = dev_backup_model_allowed(backup)
            if not allowed:
                self._note_backup_switch_outcome(f"blocked:{block}")
                try:
                    log_event("backup_model_switch_blocked", f"{backup} — {block}")
                except Exception:
                    pass
                add_system_log(
                    self.role,
                    "warning",
                    f"Backup switch skipped — {backup} ({block})",
                )
                return False
            armed = arm_backup_for_agent(
                "dev",
                board_task,
                reason=reason,
                force=True,
            )
            if armed or backup:
                try:
                    from backend.services.ollama_warmup import maybe_vram_unload_primary

                    maybe_vram_unload_primary(primary, backup=backup)
                except Exception:
                    pass
                self.model = backup
                self._mid_step_backup_switched = True
                self._model_switches = int(getattr(self, "_model_switches", 0) or 0) + 1
                add_system_log(
                    self.role,
                    "info",
                    f"{log_label} → {backup} (after {plan_n} plan / {text_n} text rejects)",
                )
                try:
                    log_event("backup_model_switched", f"{backup} — {reason[:180]}")
                except Exception:
                    pass
                self._note_backup_switch_outcome("switched")
                return True
        except Exception:
            pass
        return False

    def _note_backup_switch_outcome(self, outcome: str) -> None:
        try:
            from backend.services.step_diagnostics import get_active_trace

            trace = get_active_trace()
            if trace:
                trace.note_backup_switch_outcome(str(outcome or "").strip())
        except Exception:
            pass

    def _text_rejection_park_allowed(self, task_id: Optional[str]) -> bool:
        """When force-patch is latched, require a backup attempt before Needs User park."""
        if not task_id:
            return True
        board_task = find_task_by_id(str(task_id))
        if not board_task or not board_task.get("forcePatchNextDevStep"):
            return True
        try:
            from backend.services.backup_model import backup_model, dev_backup_model_allowed, primary_model
            from backend.services.step_diagnostics import get_active_trace
            from backend.services.workflow_settings import get_workflow_settings

            if not get_workflow_settings().get("enableBackupModelOnStuck", True):
                return True
            backup = backup_model("dev")
            primary = primary_model("dev")
            if not backup or backup == primary:
                return True
            allowed, _block = dev_backup_model_allowed(backup)
            if not allowed:
                return True
            if getattr(self, "_mid_step_backup_switched", False):
                return True
            trace = get_active_trace()
            outcome = str(getattr(trace, "backup_switch_outcome", "") or "") if trace else ""
            if outcome.startswith("blocked:") or outcome == "switched":
                return True
            return False
        except Exception:
            return True

    def _revert_dev_backup_model(self, task_id: Optional[str], *, reason: str = "") -> bool:
        """Restore primary Dev model when backup repeats safety refusals."""
        if self.role != "Developer" or not getattr(self, "_mid_step_backup_switched", False):
            return False
        try:
            from backend.services.backup_model import primary_model
            from backend.services.step_diagnostics import log_event

            primary = primary_model("dev")
            if primary:
                self.model = primary
            self._mid_step_backup_switched = False
            add_system_log(
                self.role,
                "warning",
                f"Reverted to primary model {primary or '?'} — {reason[:120]}",
            )
            try:
                log_event("backup_model_reverted", f"{primary} — {reason[:180]}")
            except Exception:
                pass
            return True
        except Exception:
            return False

    def _maybe_switch_backup_on_forced_patch_refusal(
        self,
        *,
        task_id: Optional[str],
        plan_n: int,
        text_n: int,
        reason: str,
        content: str = "",
    ) -> None:
        if not getattr(self, "_forced_patch_step", False):
            return
        if self._is_safety_refusal(content):
            return
        self._switch_dev_backup_model(
            task_id=task_id,
            plan_n=plan_n,
            text_n=text_n,
            reason=reason,
            log_label="Forced-patch backup switch",
        )

    def _maybe_switch_backup_on_text_reject(
        self,
        *,
        task_id: Optional[str],
        plan_n: int,
        text_n: int,
        reason: str,
        content: str = "",
    ) -> bool:
        if self._is_safety_refusal(content):
            return False
        return self._switch_dev_backup_model(
            task_id=task_id,
            plan_n=plan_n,
            text_n=text_n,
            reason=reason,
            log_label="Text-reject backup switch",
        )

    def _maybe_switch_backup_on_first_refusal(
        self,
        *,
        task_id: Optional[str],
        plan_n: int,
        text_n: int,
        reason: str,
    ) -> bool:
        """Switch backup on first safety/meta refusal (local models often refuse once)."""
        return self._switch_dev_backup_model(
            task_id=task_id,
            plan_n=plan_n,
            text_n=text_n,
            reason=reason,
            log_label="Refusal backup switch",
        )

    def _maybe_switch_backup_on_identical_text(
        self,
        *,
        task_id: Optional[str],
        plan_n: int,
        text_n: int,
        reason: str,
    ) -> bool:
        """Switch to backup coder when the model repeats the same apology text."""
        return self._switch_dev_backup_model(
            task_id=task_id,
            plan_n=plan_n,
            text_n=text_n,
            reason=reason,
            log_label="Identical-text backup switch",
        )

    def _is_slim_recovery_step(self, task_id: Optional[str]) -> bool:
        if not task_id:
            return False
        try:
            from backend.services.sprint_service import _should_slim_dev_prompt

            board_task = find_task_by_id(str(task_id))
            return bool(board_task and _should_slim_dev_prompt(board_task))
        except Exception:
            return False

    @staticmethod
    def _resolve_text_reject_target_path(task_id: Optional[str]) -> str:
        if not task_id:
            return ""
        try:
            from backend.services.file_blocker import resolve_dev_edit_target_path

            board_task = find_task_by_id(str(task_id))
            if board_task:
                return str(resolve_dev_edit_target_path(board_task) or "").strip()
        except Exception:
            pass
        return ""

    def _execute_synthetic_read_fallback(
        self,
        messages: List[Dict[str, Any]],
        *,
        task_id: Optional[str],
        target: str,
        tools_used: set[str],
    ) -> bool:
        """Cursor-like fallback: execute read_file when forced tool mode still gets prose."""
        path = str(target or "").strip()
        if not path:
            return False
        from backend.services.file_blocker import validate_dev_edit_target_path

        if not validate_dev_edit_target_path(path):
            if task_id:
                path = ScrumAgent._resolve_text_reject_target_path(task_id)
            if not path or not validate_dev_edit_target_path(path):
                return False
        try:
            from backend.agents.registry import AGENT_MAP
            from backend.services.step_diagnostics import get_active_trace, log_event, log_tool

            agent_id = next((aid for aid, a in AGENT_MAP.items() if a is self), "dev")
            add_system_log(
                self.role,
                "warning",
                f"Forced tool mode text-only — synthetic read_file on {path}",
            )
            log_event("synthetic_read_fallback", path)
            result = execute_tool(
                agent_id,
                "read_file",
                {"path": path},
                task_id=task_id,
                source="agent",
            )
            tools_used.add("read_file")
            summary = str(getattr(result, "tool_output", "") or getattr(result, "summary", "") or "")
            log_tool("read_file", bool(getattr(result, "success", False)), summary)
            if task_id:
                record_task_transcript(
                    task_id,
                    "tool",
                    summary,
                    agent=self.role,
                    toolName="read_file",
                    toolSuccess=bool(getattr(result, "success", False)),
                )
            read_ok = bool(getattr(result, "success", False))
            board_task = find_task_by_id(str(task_id)) if task_id else None
            lint_nudge = ""
            if board_task and read_ok:
                from backend.services.lint_wall_recovery import (
                    build_lint_wall_recovery_nudge,
                    deterministic_lint_wall_patch,
                )

                lint_nudge = build_lint_wall_recovery_nudge(board_task, target_path=path)
                det = deterministic_lint_wall_patch(board_task, path, summary)
                if det:
                    det_path, old_text, new_text = det
                    patch_result = execute_tool(
                        agent_id,
                        "apply_patch",
                        {"path": det_path, "old_text": old_text, "new_text": new_text},
                        task_id=task_id,
                        source="agent",
                    )
                    if bool(getattr(patch_result, "success", False)):
                        tools_used.add("apply_patch")
                        patch_summary = str(
                            getattr(patch_result, "summary", "") or "deterministic lint-wall patch"
                        )
                        log_event("lint_wall_deterministic_patch", det_path)
                        log_tool("apply_patch", True, patch_summary)
                        messages.append(
                            {
                                "role": "system",
                                "content": (
                                    f"=== DETERMINISTIC LINT FIX ===\n"
                                    f"apply_patch({det_path}) applied automatically.\n"
                                    f"{patch_summary[:800]}"
                                ),
                            }
                        )
                        trace = get_active_trace()
                        if trace:
                            trace.note_forced_tool_mode_effective()
                        return True
            body = (
                f"=== SYNTHETIC READ ===\n"
                f"read_file({path}) executed because the model returned text-only.\n"
                f"{summary[:1200]}\n"
                "Next message MUST call apply_patch or write_file for this file."
            )
            if lint_nudge:
                body = f"{body}\n\n{lint_nudge}"
            messages.append({"role": "system", "content": body})
            trace = get_active_trace()
            if trace:
                trace.note_forced_tool_mode_effective()
            return True
        except Exception:
            return False

    def _continue_after_synthetic_read(
        self,
        messages: List[Dict[str, Any]],
        *,
        target: str,
        plan_rejection_message: str,
    ) -> bool:
        """Log continue event, arm stall watchdog, and loop to next LLM iteration."""
        from backend.services.step_diagnostics import log_event

        log_event("synthetic_read_continue", target)
        self._synthetic_read_deadline = time.monotonic() + 300
        messages.append({"role": "system", "content": plan_rejection_message})
        return True

    def _maybe_signal_tool_loop_deadlock(
        self,
        task_id: Optional[str],
        *,
        tool_name: str = "",
        same_success: int = 0,
        premature_board: bool = False,
    ) -> None:
        if self.role != "Developer" or not task_id:
            return
        if premature_board:
            self._premature_board_blocked_step = True
        from backend.services.dev_tool_loop_recovery import (
            arm_task_for_tool_loop_recovery,
            dev_tool_loop_deadlock_active,
        )
        from backend.services.duplicate_tool_policy import tool_loop_deadlock_read_threshold

        dup_success = same_success if tool_name == "read_file" else 0
        if tool_name == "read_file" and dup_success < tool_loop_deadlock_read_threshold():
            return
        if not dev_tool_loop_deadlock_active(
            duplicate_read_same_success=dup_success,
            premature_board_blocked=bool(self._premature_board_blocked_step),
        ):
            return
        if getattr(self, "_tool_loop_deadlock_signaled", False):
            return
        self._tool_loop_deadlock_signaled = True
        self._pending_tool_loop_recovery_inject = True
        live = find_task_by_id(str(task_id))
        if live:
            arm_task_for_tool_loop_recovery(live)
        try:
            from backend.services.step_diagnostics import log_event

            log_event("tool_loop_deadlock_recovery", tool_name or "premature_board")
        except Exception:
            pass

    def _inject_tool_loop_deadlock_recovery(
        self,
        messages: List[Dict[str, Any]],
        task_id: Optional[str],
    ) -> None:
        if not getattr(self, "_pending_tool_loop_recovery_inject", False):
            return
        self._pending_tool_loop_recovery_inject = False
        from backend.services.agent_efficiency import forced_tool_num_predict
        from backend.services.dev_tool_loop_recovery import persist_edit_target_on_task

        self._forced_tool_mode = True
        self._step_num_predict = forced_tool_num_predict()
        target = ""
        if task_id:
            board_task = find_task_by_id(str(task_id))
            if board_task:
                target = persist_edit_target_on_task(board_task)
        target_line = (
            f"Target file: {target}. read_file is allowed once, then apply_patch/write_file.\n"
            if target
            else ""
        )
        messages.append(
            {
                "role": "system",
                "content": (
                    "=== FORCED TOOL MODE (tool-loop deadlock recovery) ===\n"
                    + target_line
                    + "You repeated identical reads or tried to close the card without edits. "
                    "Call apply_patch or write_file now."
                ),
            }
        )

    def _stop_safety_refusal_or_park(
        self,
        task_id: Optional[str],
        *,
        text_n: int,
        content: str,
        tools_used: set[str],
        refusal_class: str = "safety_refusal",
    ) -> Optional[str]:
        """Fail fast on repeated model safety/meta refusals (Cursor-like defer)."""
        parked = self._try_park_text_rejection_loop(
            task_id,
            text_n=text_n,
            content=content,
            tools_used=tools_used,
        )
        if parked:
            return parked
        if refusal_class == "meta_refusal" and task_id:
            live = find_task_by_id(str(task_id))
            if live:
                try:
                    from backend.services.dev_refusal_triage import maybe_defer_dev_on_policy_refusal

                    deferred = maybe_defer_dev_on_policy_refusal(
                        str(task_id), live, content=content
                    )
                    if deferred:
                        add_system_log(self.role, "warning", deferred)
                        self._log_step_exit(deferred, "warning")
                        try:
                            from backend.services.step_diagnostics import get_active_trace, log_event

                            log_event("meta_refusal_stop", content[:160])
                            trace = get_active_trace()
                            if trace:
                                trace.note_text_refusal("meta_refusal", content[:120])
                        except Exception:
                            pass
                        self._finish_run(status="failed", error=deferred)
                        return deferred
                except Exception:
                    pass
        if refusal_class == "meta_refusal":
            stop_msg = (
                "Stopped: model meta refusal — card deferred for sprint triage."
            )
            event_kind = "meta_refusal_stop"
        else:
            stop_msg = (
                "Stopped: model safety refusal — card deferred for sprint triage."
            )
            event_kind = "safety_refusal_stop"
        add_system_log(self.role, "warning", stop_msg)
        self._log_step_exit(stop_msg, "warning")
        try:
            from backend.services.step_diagnostics import get_active_trace, log_event

            log_event(event_kind, content[:160])
            trace = get_active_trace()
            if trace:
                trace.note_text_refusal(refusal_class, content[:120])
        except Exception:
            pass
        self._finish_run(status="failed", error=stop_msg)
        return stop_msg

    def _try_park_text_rejection_loop(
        self,
        task_id: Optional[str],
        *,
        text_n: int,
        content: str,
        tools_used: set[str],
    ) -> Optional[str]:
        """Park to Needs User before a hard text_rejection_loop stop."""
        try:
            from backend.services.dev_refusal_triage import classify_dev_text_refusal, fast_stop_refusal_class

            refusal_class = classify_dev_text_refusal(content)
            if refusal_class == "none" and self._is_safety_refusal(content):
                refusal_class = "safety_refusal"
        except Exception:
            refusal_class = "safety_refusal" if self._is_safety_refusal(content) else "none"
        fast_refusal = fast_stop_refusal_class(refusal_class)
        min_n = 1 if fast_refusal else 2
        if not task_id or text_n < min_n:
            return None
        if not self._text_rejection_park_allowed(task_id):
            return None
        board_task = find_task_by_id(str(task_id))
        if not board_task:
            return None
        write_tools = tools_used & {"write_file", "apply_patch"}
        if write_tools:
            return None
        try:
            from backend.services.dev_refusal_triage import (
                maybe_defer_dev_on_policy_refusal,
                policy_refusal_defer_recommended,
            )

            if fast_refusal and policy_refusal_defer_recommended(board_task):
                deferred = maybe_defer_dev_on_policy_refusal(
                    str(task_id),
                    board_task,
                    content=content,
                    exit_reason=refusal_class if refusal_class != "none" else "meta_refusal",
                )
                if deferred:
                    add_system_log(self.role, "warning", deferred)
                    self._log_step_exit(deferred, "warning")
                    try:
                        from backend.services.step_diagnostics import get_active_trace, log_event

                        log_event("policy_refusal_deferred", content[:160])
                        trace = get_active_trace()
                        if trace:
                            trace.note_text_refusal(
                                refusal_class if refusal_class != "none" else "meta_refusal",
                                content[:120],
                            )
                    except Exception:
                        pass
                    self._finish_run(status="failed", error=deferred)
                    return deferred
        except Exception:
            pass
        try:
            from backend.services.sprint_service import _try_move_to_needs_user_with_reason
            from backend.services.step_diagnostics import log_event
            from backend.services.workflow_settings import get_workflow_settings
            from backend.services.needs_user_guard import current_sprint_step

            target = self._resolve_text_reject_target_path(task_id) or "target file"
            ws = get_workflow_settings()
            backup_hint = ""
            if ws.get("enableBackupModelOnStuck", True):
                try:
                    from backend.services.backup_model import backup_model, dev_backup_model_allowed

                    b = backup_model("dev")
                    if b and dev_backup_model_allowed(b)[0]:
                        backup_hint = " Try the configured backup coder model or manual edit."
                except Exception:
                    pass
            refuse_hash = hashlib.sha256(
                str(content or "").encode("utf-8", errors="replace")
            ).hexdigest()[:8]
            msg = (
                f"Model returned text-only ({text_n}×) instead of tools on "
                f"'{board_task.get('title')}' (sprint step {current_sprint_step()}, "
                f"ref={refuse_hash}). "
                f"Manual edit or split may be required on {target}.{backup_hint}"
            )
            if refusal_class == "safety_refusal":
                try:
                    from backend.services.board_service import move_board_stage
                    from backend.services.step_diagnostics import log_event

                    move_board_stage(str(task_id), "Blocked")
                    log_event("safety_refusal_blocked", target[:160])
                    stop_msg = (
                        f"Blocked: model safety refusal on {target}. "
                        "Use backup model, agent_file_tool.py, or split the card."
                    )
                    add_system_log(self.role, "warning", stop_msg)
                    self._log_step_exit(stop_msg, "warning")
                    self._finish_run(status="failed", error=stop_msg)
                    return stop_msg
                except Exception:
                    pass
            try:
                from backend.services.workflow_settings import get_execution_profile

                if ws.get("autonomousMode") and get_execution_profile(ws) == "implementer":
                    from backend.services.backup_model import arm_backup_for_agent
                    from backend.services.dev_refusal_triage import (
                        diagnose_dev_refusal,
                        defer_dev_card,
                    )

                    if ws.get("enableBackupModelOnStuck", True):
                        arm_backup_for_agent(
                            "dev",
                            board_task,
                            reason="text rejection loop (autonomous)",
                            force=True,
                        )
                    diagnosis = diagnose_dev_refusal(
                        board_task,
                        exit_reason="text_rejection_loop",
                        agent_result=content,
                    )
                    if defer_dev_card(str(task_id), diagnosis):
                        stop_msg = (
                            f"Deferred: text rejection on {target} — "
                            "picking another card (autonomous triage)."
                        )
                        log_event("policy_refusal_deferred", content[:160])
                        add_system_log(self.role, "warning", stop_msg)
                        self._log_step_exit(stop_msg, "warning")
                        self._finish_run(status="failed", error=stop_msg)
                        return stop_msg
            except Exception:
                pass
            parked, park_block = _try_move_to_needs_user_with_reason(
                task_id,
                board_task,
                msg,
                kind="stuck_loop",
                safety_refusal=fast_refusal,
                step_text_rejections=text_n,
            )
            if not parked:
                try:
                    log_event(
                        "needs_user_park_blocked",
                        park_block or "text_rejection_loop",
                    )
                except Exception:
                    pass
                return None
            try:
                log_event("needs_user_parked", f"text_rejection_loop on {target}")
            except Exception:
                pass
            stop_msg = (
                f"Parked: text rejection loop — model refused tools on {target}. "
                "Card moved to Needs User."
            )
            add_system_log(self.role, "warning", stop_msg)
            self._log_step_exit(stop_msg, "warning")
            self._finish_run(status="failed", error=stop_msg)
            return stop_msg
        except Exception:
            return None

    def _maybe_stop_after_dev_phase_nudge(
        self, tools_used: set[str]
    ) -> Optional[Tuple[str, str]]:
        """After explore nudge, stop if the model still did not write."""
        phase_graph = getattr(self, "_dev_phase_graph", None)
        if phase_graph is None:
            return None
        action = phase_graph.after_llm_turn_without_write()
        if not action.stop_reason:
            return None
        stop_msg = action.stop_message or action.stop_reason
        add_system_log(self.role, "warning", stop_msg)
        from backend.services.step_diagnostics import log_event

        log_event(action.stop_reason, stop_msg)
        if action.stop_reason in {
            "read_only_no_edits",
            "explore_budget_exhausted",
            "duplicate_tool",
            "text_rejection_loop",
            "llm_call_failed",
        }:
            self._mark_force_patch_next_dev_step(action.stop_reason)
        self._log_step_exit(stop_msg, "warning")
        self._finish_run(status="failed", error=stop_msg)
        return action.stop_reason, stop_msg

    def _mark_force_patch_next_dev_step(self, stop_reason: Optional[str]) -> None:
        from backend.services.sprint_speed_gates import DEV_STALL_FORCE_PATCH_EXITS

        reason = str(stop_reason or "").strip().lower()
        if reason not in DEV_STALL_FORCE_PATCH_EXITS:
            return
        task_id = state.ACTIVE_SPRINT_TASK_ID
        if not task_id:
            return
        try:
            board_task = find_task_by_id(str(task_id))
            if board_task:
                board_task["forcePatchNextDevStep"] = True
        except Exception:
            pass

    def _finish_run(self, *, status: str = "completed", error: Optional[str] = None) -> None:
        """Sync live DevPhaseGraph onto the agent run, then finish (persists lastStepProgress)."""
        phase_graph = getattr(self, "_dev_phase_graph", None)
        if phase_graph is not None:
            try:
                snap = phase_graph.snapshot()
                update_run(
                    dev_phase=str(snap.get("label") or phase_graph.label()),
                    dev_phase_graph=snap,
                )
            except Exception:
                pass
        finish_run(status=status, error=error)  # type: ignore[arg-type]

    def _resolve_backup_model(self) -> str:
        key = self._role_to_model_key(self.role)
        if key:
            try:
                backup = str((getattr(state, "BACKUP_MODELS", None) or {}).get(key) or "").strip()
                if backup:
                    return backup
            except Exception:
                pass
        try:
            pid = getattr(state, "CURRENT_PROJECT_ID", None)
            storage = getattr(state, "storage", None)
            if storage and pid and hasattr(storage, "load_project"):
                meta = storage.load_project(pid)
                if isinstance(meta, dict):
                    meta_key = {
                        "Product Owner": "po_backup_model",
                        "Developer": "dev_backup_model",
                        "Code Reviewer": "cr_backup_model",
                        "QA Tester": "qa_backup_model",
                    }.get(self.role, "dev_backup_model")
                    return str(meta.get(meta_key) or "").strip()
        except Exception:
            pass
        return ""

    def _apply_phase_model_routing(self) -> str:
        """Select Explore vs Patch Ollama model; return model name in use."""
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
        if self.role == "Product Owner" and getattr(self, "_plan_outline_no_tools", False):
            from backend.services.agent_efficiency import plan_outline_model

            chosen, reason = plan_outline_model(ws)
            if not chosen:
                add_system_log(
                    self.role,
                    "error",
                    f"Plan outline model not configured ({reason}) — set PO primary, "
                    "planOutlineModel, or discordModelPresetFast in Workflow.",
                )
                return str(self.model or "")
            prev = str(self.model or "")
            if chosen and chosen != prev:
                try:
                    from backend.services.ollama_warmup import maybe_vram_unload_primary, warm_model

                    if ws.get("enableVramAwareModelSwap", True):
                        maybe_vram_unload_primary(prev, backup=chosen)
                    warm_model(chosen, timeout_sec=2.0)
                except Exception:
                    pass
                self.model = chosen
                add_system_log(
                    self.role,
                    "info",
                    f"Plan outline model: {prev or '?'} → {chosen} ({reason})",
                )
            elif chosen:
                self.model = chosen
            from backend import state

            state.LAST_MODEL_ROUTE_REASON = str(reason or "")
            return str(self.model or chosen)
        if getattr(self, "_mid_step_backup_switched", False):
            pinned = str(self.model or "").strip()
            if pinned:
                if not getattr(self, "_backup_model_pinned_logged", False):
                    try:
                        from backend.services.step_diagnostics import log_event

                        log_event("backup_model_pinned", pinned)
                    except Exception:
                        pass
                    self._backup_model_pinned_logged = True
                return pinned
        from backend.services.agent_efficiency import effective_role_model
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
        phase = None
        phase_graph = getattr(self, "_dev_phase_graph", None)
        if phase_graph is not None:
            phase = getattr(phase_graph, "phase", None)
        if self.role == "Developer" and not str(phase or "").strip():
            phase = "explore"
        pending = getattr(self, "_patch_recovery_paths", None) or set()
        read_ok = getattr(self, "_patch_recovery_read_ok", None) or set()
        needs_read = {p for p in pending if p and p not in read_ok}
        defer_patch = bool(needs_read) or bool(getattr(self, "_forced_tool_mode", False))
        # Always prefer live project primary over registry init defaults.
        primary = self.sync_role_primary_model()
        self._primary_model = str(primary or self.model or "")
        chosen, reason = effective_role_model(
            role=self.role,
            phase=phase,
            primary_model=str(self._primary_model or primary),
            backup_model=self._resolve_backup_model(),
            ws=ws,
            defer_patch_routing=defer_patch,
        )
        from backend import state

        state.LAST_MODEL_ROUTE_REASON = str(reason or "")
        prev = str(self.model or "")
        if chosen and chosen != prev:
            try:
                from backend.services.ollama_warmup import maybe_vram_unload_primary, warm_model

                if ws.get("enableVramAwareModelSwap", True):
                    maybe_vram_unload_primary(prev, backup=chosen)
                warm_model(chosen, timeout_sec=2.0)
            except Exception:
                pass
            self.model = chosen
            self._model_switches = int(getattr(self, "_model_switches", 0) or 0) + 1
            add_system_log(
                self.role,
                "info",
                f"Phase model routing: {prev or '?'} → {chosen} ({reason})",
            )
        elif chosen:
            self.model = chosen
        return str(self.model or primary)

    def _log_step_exit(self, message: str, log_type: str = "warning") -> None:
        # Agent loop stop: duplicate tools, max failures, max iterations, or step duration.
        if message.startswith(("Stopped:", "Timed out:", "Max tool iterations")):
            add_system_log(self.role, log_type, f"Agent loop stop: {message}")
        else:
            add_system_log(self.role, log_type, message)

    def _step_timeout_message(self, max_duration_sec: int) -> str:
        mins = max(1, int(round(max_duration_sec / 60)))
        return (
            f"Timed out: agent step exceeded {mins} min — stopping to avoid an unbounded loop. "
            "Resume with Sprint step or chat."
        )

    def _publish_work_progress(
        self,
        *,
        task_id: Optional[str],
        intent: str,
        status: Optional[str] = None,
        iteration: Optional[int] = None,
        max_iterations: Optional[int] = None,
        run_status: Optional[str] = None,
        current_tool: Optional[str] = None,
        current_tool_detail: Optional[str] = None,
        clear_tool: bool = False,
        publish_activity_event: bool = False,
        prompt_section: Optional[str] = None,
        dev_phase: Optional[str] = None,
        ollama_wait_sec: Optional[int] = None,
        ollama_wait_max_sec: Optional[int] = None,
    ) -> None:
        """Emit intent + cardProgress on agent_run and sprint_progress."""
        from backend.services.step_diagnostics import build_card_work_snapshot

        card = build_card_work_snapshot(task_id=task_id) if task_id else None
        focus_ac: Optional[int] = None
        focus_sub: Optional[str] = None
        if task_id:
            active = find_task_by_id(task_id) or {}
            if active.get("focusMode") == "ac" and active.get("focusAcIndex") is not None:
                try:
                    focus_ac = int(active.get("focusAcIndex"))
                except (TypeError, ValueError):
                    pass
            if active.get("focusSubtaskId"):
                focus_sub = str(active.get("focusSubtaskId"))
        phase_graph = getattr(self, "_dev_phase_graph", None)
        phase_label = dev_phase
        phase_snap: Optional[Dict[str, Any]] = None
        if phase_graph is not None:
            phase_snap = phase_graph.snapshot()
            if phase_label is None:
                phase_label = phase_snap.get("label") or phase_graph.label()
        update_kwargs: Dict[str, Any] = {
            "intent": intent,
            "card_progress": card,
        }
        if phase_label is not None:
            update_kwargs["dev_phase"] = phase_label
        if phase_snap is not None:
            update_kwargs["dev_phase_graph"] = phase_snap
        if prompt_section is not None:
            update_kwargs["prompt_section"] = prompt_section
        if focus_ac is not None:
            update_kwargs["focus_ac_index"] = focus_ac
        if focus_sub:
            update_kwargs["focus_subtask_id"] = focus_sub
        if run_status is not None:
            update_kwargs["status"] = run_status
        if iteration is not None:
            update_kwargs["iteration"] = iteration
        if max_iterations is not None:
            update_kwargs["max_iterations"] = max_iterations
        if clear_tool:
            update_kwargs["clear_tool"] = True
        elif current_tool is not None:
            update_kwargs["current_tool"] = current_tool
        if current_tool_detail is not None:
            update_kwargs["current_tool_detail"] = current_tool_detail
        elif clear_tool:
            update_kwargs["clear_tool_detail"] = True
        update_run(**update_kwargs)

        if task_id and state.SPRINT_PROGRESS_MAX:
            from backend.services.sprint_service import publish_sprint_progress

            active = find_task_by_id(task_id) or {}
            publish_sprint_progress(
                phase="sprint_step",
                step=state.SPRINT_PROGRESS_STEP or (iteration or 0),
                max_steps=state.SPRINT_PROGRESS_MAX,
                agent=self.role,
                task_id=task_id,
                task_title=str(active.get("title") or task_id),
                lane=get_task_lane(task_id) or "",
                status=status or intent,
                intent=intent,
                card_progress=card,
                focus_ac_index=focus_ac,
                focus_subtask_id=focus_sub,
                prompt_section=prompt_section,
                ollama_wait_sec=ollama_wait_sec,
                ollama_wait_max_sec=ollama_wait_max_sec,
                phase_cycle_cap_reached=bool(active.get("phaseCycleCapReached")),
            )
        if publish_activity_event and task_id and intent:
            from backend.agents.task_context import publish_activity

            publish_activity(
                task_id,
                "progress",
                intent,
                role=self.role,
                agent=self.role,
            )

    def _execute_single_tool_call(
        self,
        call: Any,
        *,
        task_id: Optional[str],
        agent_id: str,
        run_id: str,
        user_prompt: str,
        failed_tool_keys: List[Tuple[str, str]],
        successful_tool_keys: List[Tuple[str, str]],
        total_failures: List[int],
        max_tool_failures: int,
    ) -> Tuple[str, Dict[str, Any], ToolExecutionResult, Optional[str]]:
        """Returns (tool_name, arguments, result, early_stop_message)."""
        from backend.agents.tool_outcomes import sanitize_tool_args_for_log, summarize_tool_args
        from backend.services.step_diagnostics import build_live_intent

        tool_name = call.function.name
        arguments = normalize_tool_arguments(call.function.arguments)
        from backend.services.board_tool_args import repair_sprint_board_tool_arguments

        arguments = repair_sprint_board_tool_arguments(
            tool_name, arguments, task_id=task_id
        )
        tool_summary = summarize_tool_args(tool_name, arguments)
        key = (tool_name, json.dumps(arguments, sort_keys=True, default=str))

        def _duplicate_success_key() -> Tuple[str, str]:
            if tool_name == "run_command" and isinstance(arguments, dict):
                from backend.services.duplicate_tool_policy import normalize_run_command_for_duplicate

                cmd = normalize_run_command_for_duplicate(str(arguments.get("command") or ""))
                return (tool_name, json.dumps({"command": cmd}, sort_keys=True))
            return key

        dup_key = _duplicate_success_key()

        from backend.services.dev_phase_graph import DevPhaseGraph, FORCED_PATCH_EXPLORE_BLOCK
        from backend.services.tool_execution_service import ToolExecutionResult

        graph = getattr(self, "_dev_phase_graph", None)
        if isinstance(graph, DevPhaseGraph) and graph.should_block_explore_tool(tool_name):
            if self._recovery_read_path_allowed(tool_name, arguments, task_id=task_id):
                try:
                    from backend.services.step_diagnostics import log_event

                    log_event(
                        "forced_patch_read_allowed",
                        str((arguments or {}).get("path") or "")[:120],
                    )
                except Exception:
                    pass
            else:
                add_system_log(self.role, "warning", FORCED_PATCH_EXPLORE_BLOCK)
                blocked = ToolExecutionResult(
                    tool_name=tool_name,
                    arguments=arguments if isinstance(arguments, dict) else {},
                    safe_args=sanitize_tool_args_for_log(tool_name, arguments),
                    tool_output=FORCED_PATCH_EXPLORE_BLOCK,
                    success=False,
                    duration_ms=0,
                    timestamp="",
                    agent=self.role,
                    agent_id=agent_id,
                    task_id=task_id,
                    source="agent",
                    run_id=run_id,
                )
                return tool_name, arguments, blocked, None

        def _track_fingerprint(*, block: bool = False) -> None:
            if not task_id:
                return
            state.STEP_TOOL_FINGERPRINT_KEYS.append(key)
            live = find_task_by_id(task_id)
            if not live:
                return
            from backend.agents.tool_fingerprints import (
                block_tool_fingerprint_on_task,
                record_tool_fingerprint_on_task,
            )

            if block:
                block_tool_fingerprint_on_task(live, tool_name, arguments)
                state.STEP_TOOL_BLOCK_KEYS.append(key)
            else:
                record_tool_fingerprint_on_task(live, tool_name, arguments)

        # Hard-skip fingerprints blocked on a prior stuck step — never call execute_tool.
        from backend.services.duplicate_tool_policy import duplicate_cross_step_block_applies

        if task_id and duplicate_cross_step_block_applies(tool_name):
            from backend.agents.tool_fingerprints import is_tool_fingerprint_blocked
            from backend.services.po_clarification import is_po_needs_po_advance

            live_task = find_task_by_id(task_id)
            if is_tool_fingerprint_blocked(live_task, tool_name, arguments) and not is_po_needs_po_advance(
                tool_name, arguments
            ):
                from backend.services.dev_tool_loop_recovery import (
                    build_blocked_board_recovery_hint,
                    is_premature_lane_update,
                )

                cmd = str((arguments or {}).get("command") or tool_summary)[:120]
                recovery_hint = (
                    build_blocked_board_recovery_hint(live_task)
                    if tool_name == "update_board" and is_premature_lane_update(arguments)
                    else "Change approach or edit files before retrying."
                )
                tool_output = (
                    f"[blocked fingerprint] Tool '{tool_name}' with these args was blocked "
                    "after a prior stuck step"
                    + (f" ({cmd})" if cmd else "")
                    + f". {recovery_hint}"
                )
                if tool_name == "update_board" and is_premature_lane_update(arguments):
                    self._maybe_signal_tool_loop_deadlock(task_id, premature_board=True)
                skip_intent = f"Blocked fingerprint {tool_name}"
                self._publish_work_progress(
                    task_id=task_id,
                    intent=skip_intent,
                    status=skip_intent,
                    run_status="thinking",
                    clear_tool=True,
                    publish_activity_event=True,
                )
                add_system_log(self.role, "info", skip_intent)
                board_stop = None
                with _FAILURE_LOCK:
                    failed_tool_keys.append(key)
                    total_failures[0] += 1
                    blocked_repeats = failed_tool_keys.count(key)
                if self.role == "Developer" and tool_name == "update_board":
                    from backend.services.dev_tool_loop_recovery import handle_developer_board_blocked_retry

                    board_stop = handle_developer_board_blocked_retry(
                        self, task_id, tool_output
                    )
                _track_fingerprint()
                _log_duplicate_skip(
                    agent=self.role,
                    tool_name=tool_name,
                    arguments=arguments,
                    tool_output=tool_output,
                    task_id=task_id,
                    run_id=run_id,
                    success=False,
                )
                safe_args = sanitize_tool_args_for_log(tool_name, arguments)
                result = ToolExecutionResult(
                    tool_name=tool_name,
                    arguments=arguments,
                    safe_args=safe_args,
                    tool_output=tool_output,
                    success=False,
                    duration_ms=0,
                    timestamp="",
                    agent=self.role,
                    agent_id=agent_id,
                    task_id=task_id,
                    source="agent",
                    run_id=run_id,
                )
                setattr(result, "duplicate_skip", True)
                if board_stop:
                    return tool_name, arguments, result, board_stop
                if blocked_repeats >= 2 or total_failures[0] >= max_tool_failures:
                    cap_msg = (
                        f"Stopped: blocked fingerprint '{tool_name}' repeated {blocked_repeats} "
                        f"time(s) this step (limit {max_tool_failures}). "
                        f"{recovery_hint}"
                    )
                    return tool_name, arguments, result, cap_msg
                po_stop = None
                if self.role == "Product Owner" and tool_name == "update_board" and task_id:
                    from backend.services.po_clarification import finish_po_board_noop

                    _ok, po_stop = finish_po_board_noop(task_id, arguments)
                return tool_name, arguments, result, po_stop

        with _FAILURE_LOCK:
            same_success = successful_tool_keys.count(dup_key)

        from backend.services.duplicate_tool_policy import (
            duplicate_in_step_hard_stop_applies,
            duplicate_in_step_soft_skip_applies,
        )

        def _read_file_dup_skip_ok() -> bool:
            if tool_name != "read_file":
                return True
            from backend.workspace.files import read_file_in_step_duplicate_skip_allowed

            return read_file_in_step_duplicate_skip_allowed(arguments)

        if (
            _read_file_dup_skip_ok()
            and duplicate_in_step_hard_stop_applies(tool_name)
            and same_success >= SAME_ARGS_SUCCESS_LIMIT - 1
        ):
            live_task = find_task_by_id(task_id) if task_id else None
            from backend.services.duplicate_tool_policy import duplicate_loop_should_hard_stop

            if duplicate_loop_should_hard_stop(same_success, limit=SAME_ARGS_SUCCESS_LIMIT):
                cmd_hint = ""
                if tool_name == "run_command" and isinstance(arguments, dict):
                    cmd_hint = str(arguments.get("command") or "")[:80]
                    from backend.services.duplicate_tool_policy import is_verify_command

                    if is_verify_command(cmd_hint):
                        replay_pair = _resolve_in_step_duplicate_replay(
                            tool_name, arguments, live_task, same_success
                        )
                        if replay_pair:
                            tool_output, _ok = replay_pair
                            skip_intent = f"Skipped duplicate verify: {cmd_hint}"
                            self._publish_work_progress(
                                task_id=task_id,
                                intent=skip_intent,
                                status=skip_intent,
                                run_status="thinking",
                                clear_tool=True,
                            )
                            add_system_log(self.role, "info", skip_intent)
                            with _FAILURE_LOCK:
                                successful_tool_keys.append(dup_key)
                            _track_fingerprint()
                            _log_duplicate_skip(
                                agent=self.role,
                                tool_name=tool_name,
                                arguments=arguments,
                                tool_output=tool_output,
                                task_id=task_id,
                                run_id=run_id,
                                success=True,
                            )
                            safe_args = sanitize_tool_args_for_log(tool_name, arguments)
                            result = ToolExecutionResult(
                                tool_name=tool_name,
                                arguments=arguments,
                                safe_args=safe_args,
                                tool_output=tool_output,
                                success=True,
                                duration_ms=0,
                                timestamp="",
                                agent=self.role,
                                agent_id=agent_id,
                                task_id=task_id,
                                source="agent",
                                run_id=run_id,
                            )
                            setattr(result, "duplicate_skip", True)
                            return tool_name, arguments, result, None
                stop_msg = _duplicate_loop_stop_message(tool_name, arguments, same_success)
                self._log_step_exit(stop_msg, "warning")
                self._publish_work_progress(
                    task_id=task_id,
                    intent=f"Stopped duplicate loop {tool_name}"
                    + (f": {cmd_hint}" if cmd_hint else ""),
                    status=stop_msg[:200],
                    run_status="failed",
                    clear_tool=True,
                )
                self._finish_run(status="failed", error=stop_msg)
                _track_fingerprint(block=True)
                _log_duplicate_skip(
                    agent=self.role,
                    tool_name=tool_name,
                    arguments=arguments,
                    tool_output=stop_msg,
                    task_id=task_id,
                    run_id=run_id,
                    success=False,
                )
                safe_args = sanitize_tool_args_for_log(tool_name, arguments)
                result = ToolExecutionResult(
                    tool_name=tool_name,
                    arguments=arguments,
                    safe_args=safe_args,
                    tool_output=stop_msg,
                    success=False,
                    duration_ms=0,
                    timestamp="",
                    agent=self.role,
                    agent_id=agent_id,
                    task_id=task_id,
                    source="agent",
                    run_id=run_id,
                )
                return tool_name, arguments, result, stop_msg

            replay_pair = _resolve_in_step_duplicate_replay(
                tool_name, arguments, live_task, same_success
            )
            if replay_pair:
                tool_output, success = replay_pair
                skip_intent = f"Replayed duplicate {tool_name} (hard-stop avoided)"
                self._publish_work_progress(
                    task_id=task_id,
                    intent=skip_intent,
                    status=skip_intent,
                    run_status="thinking",
                    clear_tool=True,
                    publish_activity_event=True,
                )
                add_system_log(self.role, "info", skip_intent)
                with _FAILURE_LOCK:
                    successful_tool_keys.append(dup_key)
                _track_fingerprint()
                _log_duplicate_skip(
                    agent=self.role,
                    tool_name=tool_name,
                    arguments=arguments,
                    tool_output=tool_output,
                    task_id=task_id,
                    run_id=run_id,
                )
                safe_args = sanitize_tool_args_for_log(tool_name, arguments)
                result = ToolExecutionResult(
                    tool_name=tool_name,
                    arguments=arguments,
                    safe_args=safe_args,
                    tool_output=tool_output,
                    success=success,
                    duration_ms=0,
                    timestamp="",
                    agent=self.role,
                    agent_id=agent_id,
                    task_id=task_id,
                    source="agent",
                    run_id=run_id,
                )
                setattr(result, "duplicate_skip", True)
                setattr(result, "duplicate_attempt", same_success + 1)
                if tool_name == "read_file":
                    self._maybe_signal_tool_loop_deadlock(
                        task_id, tool_name=tool_name, same_success=same_success
                    )
                po_stop = None
                if self.role == "Product Owner" and tool_name == "update_board" and task_id:
                    from backend.services.po_clarification import finish_po_board_noop

                    _ok, po_stop = finish_po_board_noop(task_id, arguments)
                return tool_name, arguments, result, po_stop
            cmd_hint = ""
            if tool_name == "run_command" and isinstance(arguments, dict):
                cmd_hint = str(arguments.get("command") or "")[:80]
            stop_msg = (
                f"Stopped: tool '{tool_name}' succeeded repeatedly with identical arguments"
                + (f" ({cmd_hint})" if cmd_hint else "")
                + ". Change approach or edit files before retrying."
            )
            self._log_step_exit(stop_msg, "warning")
            self._publish_work_progress(
                task_id=task_id,
                intent=f"Stopped duplicate {tool_name}"
                + (f": {cmd_hint}" if cmd_hint else ""),
                status=stop_msg[:200],
                run_status="failed",
                clear_tool=True,
            )
            self._finish_run(status="failed", error=stop_msg)
            _track_fingerprint(block=True)
            _log_duplicate_skip(
                agent=self.role,
                tool_name=tool_name,
                arguments=arguments,
                tool_output=stop_msg,
                task_id=task_id,
                run_id=run_id,
                success=False,
            )
            safe_args = sanitize_tool_args_for_log(tool_name, arguments)
            result = ToolExecutionResult(
                tool_name=tool_name,
                arguments=arguments,
                safe_args=safe_args,
                tool_output=stop_msg,
                success=False,
                duration_ms=0,
                timestamp="",
                agent=self.role,
                agent_id=agent_id,
                task_id=task_id,
                source="agent",
                run_id=run_id,
            )
            return tool_name, arguments, result, stop_msg

        if (
            _read_file_dup_skip_ok()
            and duplicate_in_step_soft_skip_applies(tool_name)
            and same_success >= 1
        ):
            live_task = find_task_by_id(task_id) if task_id else None
            from backend.services.duplicate_tool_policy import duplicate_loop_should_hard_stop

            if duplicate_loop_should_hard_stop(same_success, limit=SAME_ARGS_SUCCESS_LIMIT):
                stop_msg = _duplicate_loop_stop_message(tool_name, arguments, same_success)
                self._log_step_exit(stop_msg, "warning")
                self._finish_run(status="failed", error=stop_msg)
                _track_fingerprint(block=True)
                safe_args = sanitize_tool_args_for_log(tool_name, arguments)
                result = ToolExecutionResult(
                    tool_name=tool_name,
                    arguments=arguments,
                    safe_args=safe_args,
                    tool_output=stop_msg,
                    success=False,
                    duration_ms=0,
                    timestamp="",
                    agent=self.role,
                    agent_id=agent_id,
                    task_id=task_id,
                    source="agent",
                    run_id=run_id,
                )
                return tool_name, arguments, result, stop_msg

            replay_pair = _resolve_in_step_duplicate_replay(
                tool_name, arguments, live_task, same_success
            )
            if replay_pair:
                tool_output, success = replay_pair
                skip_intent = f"Skipped duplicate {tool_name}"
                if tool_name == "run_command":
                    skip_intent = f"Skipped duplicate run_command: {str(arguments.get('command') or '')[:100]}"
                self._publish_work_progress(
                    task_id=task_id,
                    intent=skip_intent,
                    status=skip_intent,
                    run_status="thinking",
                    clear_tool=True,
                    publish_activity_event=True,
                )
                add_system_log(self.role, "info", skip_intent)
                with _FAILURE_LOCK:
                    successful_tool_keys.append(dup_key)
                _track_fingerprint()
                _log_duplicate_skip(
                    agent=self.role,
                    tool_name=tool_name,
                    arguments=arguments,
                    tool_output=tool_output,
                    task_id=task_id,
                    run_id=run_id,
                )
                safe_args = sanitize_tool_args_for_log(tool_name, arguments)
                result = ToolExecutionResult(
                    tool_name=tool_name,
                    arguments=arguments,
                    safe_args=safe_args,
                    tool_output=tool_output,
                    success=success,
                    duration_ms=0,
                    timestamp="",
                    agent=self.role,
                    agent_id=agent_id,
                    task_id=task_id,
                    source="agent",
                    run_id=run_id,
                )
                setattr(result, "duplicate_skip", True)
                setattr(result, "duplicate_attempt", same_success + 1)
                if tool_name == "read_file":
                    self._maybe_signal_tool_loop_deadlock(
                        task_id, tool_name=tool_name, same_success=same_success
                    )
                po_stop = None
                if self.role == "Product Owner" and tool_name == "update_board" and task_id:
                    from backend.services.po_clarification import finish_po_board_noop

                    _ok, po_stop = finish_po_board_noop(task_id, arguments)
                return tool_name, arguments, result, po_stop
            add_system_log(
                self.role,
                "info",
                f"No prior output for duplicate '{tool_name}' — executing tool",
            )

        if tool_name == "write_file" and self.role == "Developer":
            path_arg = str((arguments or {}).get("path") or "")
            if path_arg:
                try:
                    from backend.workspace.files import resolve_workspace_path

                    safe = resolve_workspace_path(path_arg)
                    phys = os.path.join(state.WORKSPACE_DIR, safe)
                    if os.path.isfile(phys):
                        self._sync_patch_write_overwrite_paths(task_id)
                        from backend.services.patch_recovery import normalize_recovery_path

                        if normalize_recovery_path(path_arg) in (
                            getattr(self, "_patch_write_overwrite_paths", None) or set()
                        ):
                            try:
                                from backend.services.step_diagnostics import log_event

                                log_event(
                                    "write_file_overwrite_allowed",
                                    path_arg[:120],
                                )
                            except Exception:
                                pass
                        else:
                            new_content = (arguments or {}).get("content")
                            redirected = False
                            if new_content is not None and str(new_content):
                                try:
                                    with open(
                                        phys, encoding="utf-8", errors="replace"
                                    ) as fh:
                                        old_text = fh.read()
                                    from backend.services.step_diagnostics import log_event
                                    from backend.services.step_read_cache import (
                                        get_step_read_cache,
                                    )

                                    log_event(
                                        "write_file_redirect_apply_patch",
                                        path_arg[:120],
                                    )
                                    add_system_log(
                                        self.role,
                                        "info",
                                        f"Redirect write_file→apply_patch for existing '{path_arg}'",
                                    )
                                    get_step_read_cache(self).put(path_arg, old_text)
                                    from backend.workspace.files import record_step_file_read

                                    record_step_file_read(path_arg, old_text)
                                    tool_name = "apply_patch"
                                    arguments = {
                                        "path": path_arg,
                                        "old_text": old_text,
                                        "new_text": str(new_content),
                                    }
                                    redirected = True
                                except OSError:
                                    redirected = False
                            if not redirected:
                                from backend.services.patch_recovery import (
                                    is_tiny_existing_write_file_attempt,
                                    normalize_recovery_path as norm_path,
                                )

                                tiny_content = str(new_content or "")
                                tiny_escalated = False
                                if is_tiny_existing_write_file_attempt(
                                    path_arg, tiny_content, file_exists=True
                                ):
                                    norm = norm_path(path_arg)
                                    ow = getattr(self, "_patch_write_overwrite_paths", None)
                                    if ow is None:
                                        self._patch_write_overwrite_paths = set()
                                    self._patch_write_overwrite_paths.add(norm)
                                    esc = getattr(self, "_patch_write_escalated_paths", None)
                                    if esc is None:
                                        self._patch_write_escalated_paths = set()
                                    self._patch_write_escalated_paths.add(norm)
                                    tiny_escalated = True
                                    try:
                                        from backend.services.step_diagnostics import log_event

                                        log_event(
                                            "tiny_write_file_escalate",
                                            f"{path_arg[:80]} ({len(tiny_content)} chars)",
                                        )
                                    except Exception:
                                        pass
                                if not tiny_escalated:
                                    tool_output = (
                                        f"Error: write_file blocked — '{path_arg}' already exists. "
                                        "Use apply_patch for edits; write_file is for new files only."
                                    )
                                    add_system_log(self.role, "warning", tool_output[:200])
                                    try:
                                        from backend.services.step_diagnostics import (
                                            get_active_trace,
                                            log_event,
                                        )

                                        log_event("write_file_blocked", path_arg[:120])
                                        trace = get_active_trace()
                                        if trace:
                                            trace.note_tool_policy_deadlock(
                                                f"write_file blocked on existing path {path_arg[:80]}"
                                            )
                                    except Exception:
                                        pass
                                    try:
                                        live = find_task_by_id(task_id) if task_id else None
                                        if isinstance(live, dict):
                                            live["forcePatchNextDevStep"] = True
                                    except Exception:
                                        pass
                                    setattr(self, "_reset_dev_step_wall_clock", True)
                                    safe_args = sanitize_tool_args_for_log(
                                        "write_file", arguments
                                    )
                                    blocked = ToolExecutionResult(
                                        tool_name="write_file",
                                        arguments=arguments
                                        if isinstance(arguments, dict)
                                        else {},
                                        safe_args=safe_args,
                                        tool_output=tool_output,
                                        success=False,
                                        duration_ms=0,
                                        timestamp="",
                                        agent=self.role,
                                        agent_id=agent_id,
                                        task_id=task_id,
                                        source="agent",
                                        run_id=run_id,
                                    )
                                    return tool_name, arguments, blocked, None
                except ValueError:
                    pass

        if tool_name == "apply_patch" and self.role == "Developer":
            path_arg = str((arguments or {}).get("path") or "")
            if path_arg:
                from backend.services.patch_recovery import failed_patch_fingerprint

                fp = failed_patch_fingerprint(
                    path_arg,
                    old_text=str((arguments or {}).get("old_text") or ""),
                    new_text=str((arguments or {}).get("new_text") or ""),
                )
                prior = int((getattr(self, "_identical_patch_fail_counts", None) or {}).get(fp) or 0)
                if prior >= 1:
                    tool_output = (
                        f"Error: identical apply_patch blocked for '{path_arg}' — "
                        "read_file then use different old_text or write_file."
                    )
                    add_system_log(self.role, "warning", tool_output[:200])
                    safe_args = sanitize_tool_args_for_log(tool_name, arguments)
                    blocked = ToolExecutionResult(
                        tool_name=tool_name,
                        arguments=arguments if isinstance(arguments, dict) else {},
                        safe_args=safe_args,
                        tool_output=tool_output,
                        success=False,
                        duration_ms=0,
                        timestamp="",
                        agent=self.role,
                        agent_id=agent_id,
                        task_id=task_id,
                        source="agent",
                        run_id=run_id,
                    )
                    return tool_name, arguments, blocked, None

        if tool_name == "read_file":
            path_arg = str((arguments or {}).get("path") or "")
            if path_arg:
                from backend.services.step_read_cache import get_step_read_cache

                cached_out = get_step_read_cache(self).get(path_arg)
                if cached_out:
                    skip_intent = f"Cached read_file: {path_arg}"
                    self._publish_work_progress(
                        task_id=task_id,
                        intent=skip_intent,
                        status=skip_intent,
                        run_status="thinking",
                        clear_tool=True,
                    )
                    add_system_log(self.role, "info", skip_intent)
                    safe_args = sanitize_tool_args_for_log(tool_name, arguments)
                    cached = ToolExecutionResult(
                        tool_name=tool_name,
                        arguments=arguments if isinstance(arguments, dict) else {},
                        safe_args=safe_args,
                        tool_output=cached_out,
                        success=True,
                        duration_ms=0,
                        timestamp="",
                        agent=self.role,
                        agent_id=agent_id,
                        task_id=task_id,
                        source="agent",
                        run_id=run_id,
                    )
                    setattr(cached, "read_cache_hit", True)
                    from backend.workspace.files import record_step_file_read

                    record_step_file_read(path_arg, cached_out)
                    with _FAILURE_LOCK:
                        successful_tool_keys.append(dup_key)
                    return tool_name, arguments, cached, None

        def _on_awaiting(name: str) -> None:
            self._publish_work_progress(
                task_id=task_id,
                intent=build_live_intent(
                    phase="tool",
                    tool_name=name,
                    tool_summary=tool_summary,
                ),
                status=f"Awaiting approval: {name}",
                run_status="awaiting_approval",
                current_tool=name,
                current_tool_detail=tool_summary,
            )

        def _on_executing(name: str) -> None:
            self._publish_work_progress(
                task_id=task_id,
                intent=build_live_intent(
                    phase="tool",
                    tool_name=name,
                    tool_summary=tool_summary,
                ),
                status=f"Running {name}: {tool_summary}"[:200],
                run_status="tool_executing",
                current_tool=name,
                current_tool_detail=tool_summary,
            )

        result = execute_tool(
            agent_id,
            tool_name,
            arguments,
            task_id=task_id,
            source="agent",
            skip_approval=False,
            run_id=run_id,
            user_prompt=user_prompt,
            on_awaiting_approval=_on_awaiting,
            on_tool_executing=_on_executing,
        )
        update_run(status="thinking", clear_tool=True)

        if result.pending_approval:
            stop_msg = result.tool_output
            self._finish_run(status="awaiting_approval", error=stop_msg)
            return tool_name, arguments, result, stop_msg

        if result.success and not result.pending_approval:
            with _FAILURE_LOCK:
                successful_tool_keys.append(dup_key)
                if tool_name in ("apply_patch", "write_file"):
                    from backend.services.duplicate_tool_policy import (
                        purge_read_file_success_keys_for_path,
                    )

                    path_key = str(arguments.get("path") or "")
                    if path_key:
                        purge_read_file_success_keys_for_path(successful_tool_keys, path_key)
                        from backend.services.step_read_cache import get_step_read_cache

                        get_step_read_cache(self).invalidate(path_key)
                elif tool_name == "read_file":
                    path_key = str(arguments.get("path") or "")
                    if path_key:
                        from backend.services.step_read_cache import get_step_read_cache

                        get_step_read_cache(self).put(path_key, result.tool_output)
            _track_fingerprint()

        if not result.success and not result.pending_approval:
            out_lower = str(result.tool_output or "").lower()
            framework_feedback = tool_name == "system_verify" or (
                tool_name == "update_board"
                and str(result.tool_output or "").strip().startswith("Error:")
            )
            if not framework_feedback:
                with _FAILURE_LOCK:
                    total_failures[0] += 1
                    failed_tool_keys.append(key)
                    same_count = failed_tool_keys.count(key)
                    fail_total = total_failures[0]
            else:
                with _FAILURE_LOCK:
                    same_count = failed_tool_keys.count(key)
                    fail_total = total_failures[0]
            if tool_name in ("apply_patch", "write_file"):
                path_key = str(arguments.get("path") or "")
                if path_key:
                    from backend.workspace.files import invalidate_read_file_tracking_for_path
                    from backend.services.duplicate_tool_policy import (
                        purge_read_file_success_keys_for_path,
                    )

                    invalidate_read_file_tracking_for_path(path_key)
                    purge_read_file_success_keys_for_path(successful_tool_keys, path_key)
            _track_fingerprint()
            if tool_name == "update_board" and self.role == "Developer" and task_id:
                from backend.services.dev_tool_loop_recovery import handle_developer_board_blocked_retry

                board_stop = handle_developer_board_blocked_retry(
                    self,
                    task_id,
                    str(result.tool_output or ""),
                    ws=get_workflow_settings(),
                )
                if board_stop:
                    self._maybe_signal_tool_loop_deadlock(task_id, premature_board=True)
                    self._log_step_exit(board_stop, "error")
                    self._finish_run(status="failed", error=board_stop)
                    return tool_name, arguments, result, board_stop
            if same_count >= SAME_ARGS_FAILURE_LIMIT or (
                tool_name in PATH_TOOL_NAMES
                and same_count >= PATH_TOOL_SAME_ARGS_FAILURE_LIMIT
                and (
                    "invalid path" in (result.tool_output or "").lower()
                    or "do not retry" in (result.tool_output or "").lower()
                    or "not found" in (result.tool_output or "").lower()
                    or "stop calling" in (result.tool_output or "").lower()
                )
            ):
                stop_msg = (
                    f"Stopped: tool '{tool_name}' failed repeatedly with the same arguments. "
                    f"Last error: {result.tool_output[:200]}"
                )
                self._log_step_exit(stop_msg, "error")
                self._finish_run(status="failed", error=stop_msg)
                _track_fingerprint(block=True)
                return tool_name, arguments, result, stop_msg
            if fail_total >= max_tool_failures:
                stop_msg = (
                    f"Stopped: {total_failures[0]} tool failures this step (limit {max_tool_failures}). "
                    f"Last error ({tool_name}): {result.tool_output[:200]}"
                )
                self._log_step_exit(stop_msg, "error")
                self._finish_run(status="failed", error=stop_msg)
                return tool_name, arguments, result, stop_msg
        return tool_name, arguments, result, None

    def _step_had_successful_write(self) -> bool:
        graph = getattr(self, "_dev_phase_graph", None)
        wrote = bool(getattr(graph, "write_succeeded", False)) if graph is not None else False
        if wrote:
            return True
        try:
            from backend.services.step_diagnostics import _write_tools_succeeded, get_active_trace

            trace = get_active_trace()
            return bool(trace and _write_tools_succeeded(getattr(trace, "tools_log", None) or []))
        except Exception:
            return False

    def _dup_verify_stop_source(
        self,
        results_by_id: Dict[int, Any],
        all_calls: Sequence[Any],
        successful_tool_keys: Optional[List[Tuple[str, str]]] = None,
    ) -> Optional[str]:
        """tools_log vs seeded_keys vs this-batch skip; None if we should not stop."""
        from backend.services.duplicate_tool_policy import (
            successful_keys_include_verify,
            tools_log_has_verify,
        )

        if not self._step_had_successful_write():
            return None
        batch_skip = False
        for call in all_calls:
            res = results_by_id.get(id(call))
            if not res or len(res) < 3:
                continue
            name = str(res[0] or "")
            result = res[2]
            if name not in ("run_command", "run_test"):
                continue
            if not getattr(result, "duplicate_skip", False):
                continue
            batch_skip = True
            break
        if batch_skip:
            try:
                from backend.services.step_diagnostics import get_active_trace

                trace = get_active_trace()
                tools_log = getattr(trace, "tools_log", None) or [] if trace else []
            except Exception:
                tools_log = []
            return "tools_log" if tools_log_has_verify(tools_log) else "this_batch_dup_skip"
        if successful_keys_include_verify(successful_tool_keys):
            return "seeded_keys"
        return None

    def _should_stop_after_write_and_dup_verify(
        self,
        results_by_id: Dict[int, Any],
        all_calls: Sequence[Any],
        successful_tool_keys: Optional[List[Tuple[str, str]]] = None,
    ) -> bool:
        """True after a successful write plus a known/skipped verify — skip another LLM turn."""
        return self._dup_verify_stop_source(
            results_by_id, all_calls, successful_tool_keys=successful_tool_keys
        ) is not None

    def _process_tool_calls(
        self,
        message: Message,
        messages: List[ChatMessage],
        user_prompt: str,
        failed_tool_keys: List[Tuple[str, str]],
        successful_tool_keys: List[Tuple[str, str]],
        total_failures: List[int],
        max_tool_failures: int,
        *,
        iteration: int,
        max_iterations: int,
        tools_used: set[str],
    ) -> Optional[str]:
        """Process tool calls; return early-stop message when limits exceeded."""
        from backend.services.tool_turn_messages import assign_stable_tool_call_ids

        all_calls = list(message.tool_calls or [])
        tool_call_ids = assign_stable_tool_call_ids(all_calls)
        asst_dict = assistant_message_to_chat_dict(message)
        if asst_dict.get("tool_calls"):
            for idx, tc in enumerate(asst_dict["tool_calls"]):
                if isinstance(tc, dict) and not tc.get("id"):
                    tc["id"] = tool_call_ids[idx] if idx < len(tool_call_ids) else f"call_{idx}"
        messages.append(asst_dict)
        run = get_active_run()
        task_id = state.ACTIVE_SPRINT_TASK_ID
        from backend.agents.registry import AGENT_MAP

        agent_id = next((aid for aid, a in AGENT_MAP.items() if a is self), "dev")
        run_id = run.run_id if run else "NO-RUN"
        turn_nudges: List[Dict[str, Any]] = []
        from backend.services.agent_efficiency import apply_tool_turn_cap

        phase_name = None
        phase_graph = getattr(self, "_dev_phase_graph", None)
        if phase_graph is not None:
            phase_name = getattr(phase_graph, "phase", None)
        all_calls, deferred, turn_cap = apply_tool_turn_cap(all_calls, phase=phase_name)
        if deferred:
            names = ", ".join(
                getattr(c.function, "name", "?") for c in deferred if hasattr(c, "function")
            )
            messages.append(
                {
                    "role": "system",
                    "content": (
                        f"=== TOOL TURN CAP ({turn_cap}) ===\n"
                        f"Executed the first {turn_cap} tool call(s) this turn. "
                        f"Deferred: {names or 'additional tools'}. "
                        "Continue with those next turn if still needed."
                    ),
                }
            )
            add_system_log(
                self.role,
                "info",
                f"Tool turn cap {turn_cap}: deferred {len(deferred)} call(s) ({names})",
            )
        parallel_calls, sequential_calls = partition_tool_calls(all_calls)
        results_by_id: Dict[int, Tuple[str, Dict[str, Any], ToolExecutionResult, Optional[str]]] = {}

        if parallel_calls:
            with ThreadPoolExecutor(max_workers=min(8, len(parallel_calls))) as pool:
                future_map = {
                    pool.submit(
                        self._execute_single_tool_call,
                        call,
                        task_id=task_id,
                        agent_id=agent_id,
                        run_id=run_id,
                        user_prompt=user_prompt,
                        failed_tool_keys=failed_tool_keys,
                        successful_tool_keys=successful_tool_keys,
                        total_failures=total_failures,
                        max_tool_failures=max_tool_failures,
                    ): call
                    for call in parallel_calls
                }
                for future, call in future_map.items():
                    results_by_id[id(call)] = future.result()

        for call in sequential_calls:
            results_by_id[id(call)] = self._execute_single_tool_call(
                call,
                task_id=task_id,
                agent_id=agent_id,
                run_id=run_id,
                user_prompt=user_prompt,
                failed_tool_keys=failed_tool_keys,
                successful_tool_keys=successful_tool_keys,
                total_failures=total_failures,
                max_tool_failures=max_tool_failures,
            )

        for call_index, call in enumerate(all_calls):
            tool_name, arguments, result, early_stop = results_by_id[id(call)]
            if early_stop:
                return early_stop
            tools_used.add(tool_name)
            live_task = find_task_by_id(task_id) if task_id else None
            if live_task:
                from backend.services.task_working_context import (
                    record_tool_working_context,
                    save_task_fact_memory,
                )

                record_tool_working_context(
                    live_task,
                    tool_name=tool_name,
                    arguments=arguments,
                    tool_output=result.tool_output,
                    success=result.success,
                )
                if tool_name == "run_command":
                    cmd = str(arguments.get("command") or "")[:160]
                    save_task_fact_memory(
                        task_id=str(task_id),
                        agent_role=self.role,
                        content=f"{cmd} → {'ok' if result.success else 'FAIL'}: {(result.tool_output or '')[:300]}",
                        category="fact",
                    )
                elif self.role == "QA Tester" and tool_name in ("run_test", "run_command"):
                    save_task_fact_memory(
                        task_id=str(task_id),
                        agent_role=self.role,
                        content=f"QA {tool_name}: {'pass' if result.success else 'fail'} — {(result.tool_output or '')[:300]}",
                        category="verification",
                    )
            tc_id = (
                tool_call_ids[call_index]
                if call_index < len(tool_call_ids)
                else str(getattr(call, "id", "") or f"call_{call_index}")
            )
            self._append_tool_messages(
                messages,
                tool_name,
                arguments,
                result.tool_output,
                result.success,
                duplicate_skip=bool(getattr(result, "duplicate_skip", False)),
                duplicate_attempt=int(getattr(result, "duplicate_attempt", 0) or 0),
                tool_call_id=tc_id,
                nudge_sink=turn_nudges,
            )

        if turn_nudges:
            messages.extend(turn_nudges)

        batch = [
            (
                results_by_id[id(call)][0],
                results_by_id[id(call)][1],
                results_by_id[id(call)][2],
            )
            for call in all_calls
        ]
        self._append_observation_summary(messages, batch)
        from backend.services.step_recap import append_step_recap_after_batch_if_enabled

        self._tool_batch_index = int(getattr(self, "_tool_batch_index", 0) or 0) + 1
        append_step_recap_after_batch_if_enabled(
            messages,
            agent_role=self.role,
            task_id=task_id,
            batch=batch,
            tools_used_step=tools_used,
            successful_tool_keys=successful_tool_keys,
            iteration=iteration,
            max_iterations=max_iterations,
            tool_batch_index=self._tool_batch_index,
            phase_graph_active=getattr(self, "_dev_phase_graph", None) is not None,
        )
        write_attempted = any(
            results_by_id[id(call)][0] in ("write_file", "apply_patch") for call in all_calls
        )
        write_success = any(
            results_by_id[id(call)][0] in ("write_file", "apply_patch")
            and results_by_id[id(call)][2].success
            for call in all_calls
        )
        read_success = any(
            results_by_id[id(call)][0] == "read_file" and results_by_id[id(call)][2].success
            for call in all_calls
        )
        if write_success or read_success:
            setattr(self, "_reset_dev_step_wall_clock", True)
        if write_attempted and not write_success:
            from backend.services.llm_context import maybe_rewind_after_failed_writes

            rewinds_used = int(getattr(self, "_context_rewinds", 0) or 0)
            if rewinds_used < 2:
                removed = maybe_rewind_after_failed_writes(
                    messages,
                    write_attempted=True,
                    write_succeeded=False,
                )
                if removed:
                    self._context_rewinds = rewinds_used + 1
                    add_system_log(
                        self.role,
                        "info",
                        f"Context rewind after failed write — removed {removed} message(s) "
                        f"(rewind {self._context_rewinds}/2)",
                    )
                    from backend.services.step_diagnostics import log_event

                    log_event("context_rewind", f"removed={removed}")
                    phase_graph = getattr(self, "_dev_phase_graph", None)
                    if phase_graph is not None:
                        try:
                            phase_graph.record_context_rewind(removed_messages=int(removed))
                            self._publish_work_progress(
                                task_id=task_id,
                                intent=phase_graph.label(),
                                status=phase_graph.label(),
                                iteration=iteration,
                                max_iterations=max_iterations,
                                run_status="tool_executing",
                                publish_activity_event=True,
                                dev_phase=phase_graph.label(),
                            )
                        except Exception:
                            pass

        # Durable post-rewind / post-fail recovery: must read_file then apply_patch.
        from backend.services.patch_recovery import (
            apply_batch_to_recovery_state,
            build_patch_fail_excerpt_nudge,
            build_patch_recovery_nudge,
            build_patch_recovery_reminder,
            build_write_file_escalation_nudge,
            compute_write_overwrite_allowed_paths,
            failed_apply_patch_paths,
            failed_patch_fingerprint,
            is_read_guard_patch_failure,
            normalize_recovery_path,
            paths_needing_read_before_patch,
        )

        recovery_batch = [
            (
                results_by_id[id(call)][0],
                results_by_id[id(call)][1],
                results_by_id[id(call)][2],
            )
            for call in all_calls
        ]
        pending_paths: set = getattr(self, "_patch_recovery_paths", None) or set()
        read_ok: set = getattr(self, "_patch_recovery_read_ok", None) or set()
        injects = int(getattr(self, "_patch_recovery_injects", 0) or 0)
        identical_counts: dict = getattr(self, "_identical_patch_fail_counts", None) or {}

        # Track identical apply_patch failures; stop after 2 of the same fingerprint.
        escalate_paths: list = []
        for name, args, result in recovery_batch:
            if name != "apply_patch" or bool(getattr(result, "success", False)):
                continue
            path = str((args or {}).get("path") or "")
            fp = failed_patch_fingerprint(
                path,
                old_text=str((args or {}).get("old_text") or ""),
                new_text=str((args or {}).get("new_text") or ""),
            )
            tool_out = str(getattr(result, "tool_output", "") or "")
            read_guard_fail = is_read_guard_patch_failure(tool_out)
            if (
                path
                and injects < 2
                and (identical_counts.get(fp, 0) >= 1 or read_guard_fail)
            ):
                from backend.workspace.files import read_workspace_file

                body = read_workspace_file(path)
                if body and not str(body).startswith("Error:"):
                    messages.append(
                        {
                            "role": "system",
                            "content": build_patch_fail_excerpt_nudge(
                                path,
                                body,
                                str((args or {}).get("old_text") or ""),
                            ),
                        }
                    )
                    injects += 1
                    self._patch_recovery_injects = injects
            identical_counts[fp] = int(identical_counts.get(fp) or 0) + 1
            escalate_threshold = 2
            if task_id:
                live_scope = find_task_by_id(task_id)
                if live_scope:
                    from backend.services.file_blocker import (
                        normalize_file_path,
                        resolve_dev_edit_target_path,
                    )

                    scoped = normalize_file_path(resolve_dev_edit_target_path(live_scope))
                    if path == "pubspec.yaml" and scoped and scoped != "pubspec.yaml":
                        escalate_threshold = 1
                    integration = live_scope.get("integrationEditPaths") or []
                    if integration or str(live_scope.get("workType") or "").lower() == "integration":
                        escalate_threshold = min(escalate_threshold, 1)
                    if live_scope.get("forcePatchNextDevStep") and scoped:
                        path_norm = normalize_file_path(path)
                        if path_norm and path_norm == scoped:
                            escalate_threshold = min(escalate_threshold, 1)
            if identical_counts[fp] >= escalate_threshold:
                escalate_paths.append(path)
            # Cross-step circuit breaker fingerprint on the card.
            if task_id:
                live = find_task_by_id(task_id)
                if live:
                    try:
                        from backend.services.sprint_speed_gates import (
                            record_failed_patch_fingerprint,
                        )

                        record_failed_patch_fingerprint(live, fp)
                    except Exception:
                        pass
        self._identical_patch_fail_counts = identical_counts
        if escalate_paths:
            unique_paths = list(dict.fromkeys(p for p in escalate_paths if p))
            escalated_set = {
                normalize_recovery_path(p) for p in unique_paths if normalize_recovery_path(p)
            }
            self._patch_write_escalated_paths = escalated_set
            self._sync_patch_write_overwrite_paths(task_id)
            stop_msg = (
                "Patch escalation: identical apply_patch failed repeatedly on "
                f"{', '.join(unique_paths)}. read_file then write_file overwrite is allowed."
            )
            try:
                from backend.services.step_diagnostics import log_event

                log_event("rewrite_strategy", f"paths={','.join(unique_paths[:4])}")
            except Exception:
                pass
            messages.append(
                {
                    "role": "system",
                    "content": build_write_file_escalation_nudge(
                        unique_paths,
                        overwrite_allowed=bool(self._patch_write_overwrite_paths),
                    ),
                }
            )
            add_system_log(self.role, "warning", stop_msg)
            try:
                from backend.services.step_diagnostics import log_event

                log_event("patch_identical_escalate", ",".join(unique_paths)[:240])
            except Exception:
                pass
            if task_id and not getattr(self, "_mid_step_backup_switched", False):
                self._switch_dev_backup_model(
                    task_id=task_id,
                    plan_n=0,
                    text_n=0,
                    reason=f"patch identical escalate on {','.join(unique_paths)[:120]}",
                    log_label="Patch-loop backup switch",
                )

        write_loop_paths: list = []
        for name, args, result in recovery_batch:
            if name not in ("apply_patch", "write_file") or not bool(getattr(result, "success", False)):
                continue
            path = str((args or {}).get("path") or "")
            summary = str(getattr(result, "summary", "") or "")[:200]
            from backend.services.sprint_speed_gates import (
                identical_write_loop_reached,
                record_successful_write_fingerprint,
                successful_write_fingerprint,
            )

            fp = successful_write_fingerprint(
                path,
                summary=summary,
                old_text=str((args or {}).get("old_text") or ""),
                new_text=str((args or {}).get("new_text") or (args or {}).get("content") or ""),
            )
            if task_id:
                live = find_task_by_id(task_id)
                if live:
                    try:
                        record_successful_write_fingerprint(live, fp)
                        try:
                            from backend.services.needs_user_guard import clear_needs_user_reason_hash

                            clear_needs_user_reason_hash(live)
                        except Exception:
                            pass
                        if identical_write_loop_reached(live):
                            write_loop_paths.append(path or summary or "file")
                    except Exception:
                        pass
        if write_loop_paths:
            unique_writes = list(dict.fromkeys(p for p in write_loop_paths if p))
            stop_msg = (
                "Stopped: identical write loop — the same successful patch repeated on "
                f"{', '.join(unique_writes)}. Do not rewrite this file again; verify or split the card."
            )
            add_system_log(self.role, "warning", stop_msg)
            from backend.services.step_diagnostics import log_event

            log_event("identical_write_loop", ",".join(unique_writes)[:240])
            self._log_step_exit(stop_msg, "warning")
            self._finish_run(status="failed", error=stop_msg)
            return stop_msg

        failed_paths = failed_apply_patch_paths(recovery_batch)
        offenders = [
            p
            for p in paths_needing_read_before_patch(pending_paths, read_ok, recovery_batch)
            if p not in set(failed_paths)
        ]
        if offenders and injects < 1:
            messages.append(
                {"role": "system", "content": build_patch_recovery_reminder(offenders)}
            )
            injects += 1
            add_system_log(
                self.role,
                "warning",
                f"Patch recovery: apply_patch without fresh read_file on {', '.join(offenders)}",
            )
            from backend.services.step_diagnostics import log_event

            log_event("patch_recovery", f"blocked={','.join(offenders)}")

        if failed_paths and injects < 1:
            for p in failed_paths:
                pending_paths.add(p)
                read_ok.discard(p)
            messages.append(
                {"role": "system", "content": build_patch_recovery_nudge(failed_paths)}
            )
            injects += 1
            add_system_log(
                self.role,
                "warning",
                f"Patch recovery: must read_file then apply_patch on {', '.join(failed_paths)}",
            )
            from backend.services.step_diagnostics import log_event

            log_event("patch_recovery", f"paths={','.join(failed_paths)}")

        if task_id and injects < 2:
            live_scope = find_task_by_id(task_id)
            if live_scope:
                from backend.services.file_blocker import resolve_dev_edit_target_path
                from backend.services.patch_recovery import (
                    build_out_of_scope_patch_nudge,
                    normalize_recovery_path,
                )

                scope_target = resolve_dev_edit_target_path(live_scope)
                for name, args, result in recovery_batch:
                    if name != "apply_patch" or getattr(result, "success", False):
                        continue
                    out = str(getattr(result, "tool_output", "") or "")
                    if "scoped to" not in out.lower() or not scope_target:
                        continue
                    wrong = str((args or {}).get("path") or "")
                    if wrong and normalize_recovery_path(wrong) != normalize_recovery_path(
                        scope_target
                    ):
                        messages.append(
                            {
                                "role": "system",
                                "content": build_out_of_scope_patch_nudge(
                                    target=scope_target,
                                    wrong_path=wrong,
                                ),
                            }
                        )
                        injects += 1
                        from backend.services.step_diagnostics import log_event

                        log_event("out_of_scope_patch", wrong[:80])
                        break

        pending_paths, read_ok = apply_batch_to_recovery_state(
            pending_paths, read_ok, recovery_batch
        )
        self._patch_recovery_paths = pending_paths
        self._patch_recovery_read_ok = read_ok
        self._patch_recovery_injects = injects
        self._sync_patch_write_overwrite_paths(task_id)
        try:
            from backend.services.step_diagnostics import get_active_trace

            trace = get_active_trace()
            if trace:
                trace.note_patch_recovery(
                    pending_paths=pending_paths,
                    read_ok_paths=read_ok,
                    write_overwrite_allowed=getattr(self, "_patch_write_overwrite_paths", None)
                    or set(),
                    identical_patch_blocked=bool(
                        getattr(self, "_patch_identical_blocked", False)
                    ),
                )
        except Exception:
            pass

        auto_read_paths: set = getattr(self, "_patch_guard_auto_read_paths", None) or set()
        synthetic_continue_target = ""
        for name, args, result in recovery_batch:
            if name != "apply_patch" or bool(getattr(result, "success", False)):
                continue
            if not is_read_guard_patch_failure(str(getattr(result, "tool_output", "") or "")):
                continue
            path = normalize_recovery_path(str((args or {}).get("path") or ""))
            if not path or path in auto_read_paths:
                continue
            if self._execute_synthetic_read_fallback(
                messages,
                task_id=task_id,
                target=path,
                tools_used=tools_used,
            ):
                auto_read_paths.add(path)
                self._patch_guard_auto_read_paths = auto_read_paths
                from types import SimpleNamespace

                pending_paths, read_ok = apply_batch_to_recovery_state(
                    pending_paths,
                    read_ok,
                    [
                        (
                            "read_file",
                            {"path": path},
                            SimpleNamespace(success=True),
                        )
                    ],
                )
                self._patch_recovery_paths = pending_paths
                self._patch_recovery_read_ok = read_ok
                try:
                    from backend.services.step_diagnostics import log_event

                    log_event("synthetic_read_after_patch_guard", path[:120])
                except Exception:
                    pass
                synthetic_continue_target = path
                break
        if synthetic_continue_target:
            self._continue_after_synthetic_read(
                messages,
                target=synthetic_continue_target,
                plan_rejection_message=_PLAN_REJECTION_MESSAGE,
            )
            return _SYNTHETIC_READ_CONTINUE

        command_success = any(
            results_by_id[id(call)][0] == "run_command"
            and results_by_id[id(call)][2].success
            and not getattr(results_by_id[id(call)][2], "duplicate_skip", False)
            for call in all_calls
        )
        if write_success or command_success:
            self._inject_ac_progress_after_write(messages, task_id)
        if command_success and task_id:
            from backend.services.ac_command_match import apply_run_command_ac_ticks

            for call in all_calls:
                if not hasattr(call, "function"):
                    continue
                res = results_by_id.get(id(call))
                if not res or res[0] != "run_command" or not res[2].success:
                    continue
                if getattr(res[2], "duplicate_skip", False):
                    continue
                args = normalize_tool_arguments(call.function.arguments)
                cmd = str(args.get("command") or "")
                if cmd:
                    apply_run_command_ac_ticks(task_id, cmd, success=True)

        phase_graph = getattr(self, "_dev_phase_graph", None)
        if phase_graph is not None:
            batch_pairs = [
                (results_by_id[id(call)][0], bool(results_by_id[id(call)][2].success))
                for call in all_calls
            ]
            phase_action = phase_graph.record_batch(batch_pairs)
            from backend.services.step_diagnostics import log_event

            log_event("dev_phase", phase_graph.label())
            try:
                from backend.services.step_diagnostics import record_phase_graph

                record_phase_graph(phase_graph.snapshot())
            except Exception:
                pass
            try:
                from backend.services.llm_decision_trace import (
                    build_decision_trace,
                    decision_trace_enabled,
                )
                from backend.services.llm_debug_log import amend_llm_log_entry

                if decision_trace_enabled() and task_id:
                    detail = phase_graph.label()
                    if phase_action.nudge:
                        detail += " · explore nudge"
                    if phase_action.stop_reason:
                        detail += f" · stop={phase_action.stop_reason}"
                    amend_llm_log_entry(
                        task_id,
                        iteration,
                        decision_trace=build_decision_trace(
                            outcome="dev_phase",
                            detail=detail,
                        ),
                    )
            except Exception:
                pass
            if phase_action.nudge:
                messages.append({"role": "system", "content": phase_action.nudge})
                add_system_log(self.role, "warning", "Dev explore budget — nudged model to apply_patch")
            self._publish_work_progress(
                task_id=task_id,
                intent=phase_graph.label(),
                status=phase_graph.label(),
                iteration=iteration,
                max_iterations=max_iterations,
                run_status="tool_executing",
                publish_activity_event=True,
                dev_phase=phase_graph.label(),
            )
            if phase_action.stop_reason:
                stop_msg = phase_action.stop_message or phase_action.stop_reason
                add_system_log(self.role, "warning", stop_msg)
                log_event(phase_action.stop_reason, stop_msg)
                if phase_action.stop_reason == "explore_budget_exhausted" and task_id:
                    self._mark_force_patch_next_dev_step(phase_action.stop_reason)
                self._log_step_exit(stop_msg, "warning")
                self._finish_run(status="failed", error=stop_msg)
                return stop_msg

        verify_source = self._dup_verify_stop_source(
            results_by_id, all_calls, successful_tool_keys=successful_tool_keys
        )
        if verify_source:
            stop_msg = (
                "Stopped: files already written this step and verify command was a duplicate skip. "
                "Continuing to lint/lane advance."
            )
            add_system_log(self.role, "info", stop_msg)
            from backend.services.step_diagnostics import log_event as _log_ev

            _log_ev("verify_stop", f"source={verify_source}")
            _log_ev("max_iterations_after_writes", stop_msg)
            self._log_step_exit(stop_msg, "info")
            self._finish_run(status="completed")
            return stop_msg

        tool_summary = ", ".join(
            call.function.name for call in all_calls if hasattr(call, "function")
        )
        next_iter = min(iteration + 1, max_iterations)
        add_system_log(
            self.role,
            "info",
            f"Tool batch done ({tool_summary}); continuing to LLM iteration {next_iter}/{max_iterations}",
        )
        return None

    def execute_step(
        self,
        user_prompt: str,
        max_iterations: int = 8,
        *,
        json_only_split: bool = False,
        plan_outline_no_tools: bool = False,
        plan_outline_phase: Optional[str] = None,
        max_step_duration_sec: Optional[int] = None,
    ) -> str:
        from backend.agents.registry import configure_agent_tools

        configure_agent_tools()
        from backend.storage.memory_engine import resolve_embed_model

        self.memory.embed_model = resolve_embed_model()
        registry_tools = self.registry.get_ollama_tools()
        task_id_for_tools = state.ACTIVE_SPRINT_TASK_ID
        tools, json_only_backlog = po_execute_step_tools(
            registry_tools,
            role=self.role,
            task_id=task_id_for_tools,
            json_only_split=json_only_split,
            plan_outline_no_tools=plan_outline_no_tools,
        )
        if self.role == "Developer":
            from backend.services.dev_tool_loop_recovery import filter_developer_step_tools

            tools = filter_developer_step_tools(tools, task_id_for_tools)
        if json_only_backlog:
            if json_only_split:
                add_system_log(
                    self.role,
                    "info",
                    "PO split — JSON-only step, no tools.",
                )
            elif plan_outline_no_tools:
                if (plan_outline_phase or "").strip().lower() == "refine":
                    add_system_log(
                        self.role,
                        "info",
                        "Plan outline refine — markdown-only step, no tools.",
                    )
                else:
                    add_system_log(
                        self.role,
                        "info",
                        "Plan outline write — markdown-only step, no tools.",
                    )
            else:
                add_system_log(
                    self.role,
                    "info",
                    "Generate Features — JSON-only step, no tools.",
                )
        elif not tools:
            add_system_log(
                self.role,
                "error",
                "No tools registered for this agent — check Workflow settings and restart the backend.",
            )
        self._last_memories_used = []
        self._decisions_in_prompt = 0
        model_key = str(getattr(self, "model", "") or "")
        if getattr(self, "_step_num_ctx_model", None) != model_key:
            self._step_num_ctx = None
        self._step_num_ctx_model = model_key
        self._truncated_tool_json_retries = 0
        self._length_ctx_retried = False
        self._logged_ctx_clamp = False
        self._po_num_predict_bumped = False
        self._step_num_predict = None
        self._plan_outline_no_tools = bool(plan_outline_no_tools)
        self._plan_outline_phase = (plan_outline_phase or "").strip() or (
            "write" if plan_outline_no_tools else None
        )
        self._plan_outline_partial_parts: list[str] = []
        self._po_outline_cap_continues = 0
        ws = get_workflow_settings()
        if self.role == "Product Owner":
            from backend.services.po_clarification import PO_NUM_PREDICT_DEFAULT
            from backend.services.sampling import sampling_options_for_role
            from backend.services.workflow_settings import plan_outline_num_predict

            if plan_outline_no_tools:
                self._step_num_predict = plan_outline_num_predict(ws)
            else:
                po_opts = sampling_options_for_role(self.role, ws=ws)
                self._step_num_predict = int(po_opts.get("num_predict") or PO_NUM_PREDICT_DEFAULT)
        elif self.role == "Developer":
            from backend.services.agent_efficiency import dev_num_predict_default

            self._step_num_predict = dev_num_predict_default(ws)
        max_tool_failures = int(ws.get("maxToolFailuresPerStep", 5))
        max_duration_sec = int(ws.get("maxAgentStepDurationSec", 2700) or 2700)
        if max_step_duration_sec is not None:
            max_duration_sec = max(0, int(max_step_duration_sec))
        # Total tool calls, not LLM turns, is the meaningful work budget for a step.
        max_tool_calls = int(ws.get("maxToolCallsPerStep", 80) or 0)
        self._step_tool_call_count = 0
        self._cutoff_summarized = False
        self._skip_cutoff_summary = False
        step_started_mono = time.monotonic()
        self._mid_step_backup_switched = False
        self._backup_model_pinned_logged = False
        self._safety_refusal_cap_applied = False
        if self.role == "Developer":
            try:
                from backend import state as _state

                _state.DEV_STEP_INTRASTEP_WALL = False
            except Exception:
                pass
        setattr(self, "_use_cloud_provider", False)
        setattr(self, "_cloud_provider_config", None)
        task_id_for_session = state.ACTIVE_SPRINT_TASK_ID
        session_task = find_task_by_id(task_id_for_session) if task_id_for_session else None
        if session_task:
            from backend.services.card_session import (
                build_incremental_step_prompt,
                load_card_session_messages,
                should_resume_card_session,
            )

            if should_resume_card_session(session_task, role=self.role):
                user_prompt = build_incremental_step_prompt(session_task, user_prompt)
        try:
            if getattr(state, "SPRINT_STEP_STARTED_MONO", None) is None:
                state.SPRINT_STEP_STARTED_MONO = step_started_mono
        except Exception:
            pass
        messages: List[ChatMessage] = [
            {"role": "system", "content": self._build_system_content()},
            {"role": "user", "content": self._build_user_content(user_prompt)},
        ]
        if self.role == "Developer" and tools:
            messages.insert(1, {"role": "system", "content": _DEV_NATIVE_TOOLS_HINT})
            from backend.services.dev_refusal_triage import AUTHORIZED_CODEGEN_SYSTEM

            messages.insert(2, {"role": "system", "content": AUTHORIZED_CODEGEN_SYSTEM})
        if session_task and should_resume_card_session(session_task, role=self.role):
            prior = load_card_session_messages(session_task)
            if prior:
                prior[0] = {"role": "system", "content": self._build_system_content()}
                messages = prior
                messages.append({"role": "user", "content": self._build_user_content(user_prompt)})
        rotation_enabled = bool(getattr(state, "SPRINT_PROMPT_ROTATION_ENABLED", False))
        rotation_blocks: List[str] = list(getattr(state, "SPRINT_PROMPT_ROTATION_BLOCKS", None) or [])
        rotation_names: List[str] = list(getattr(state, "SPRINT_PROMPT_ROTATION_NAMES", None) or [])
        fixed_prefix = str(getattr(state, "SPRINT_PROMPT_FIXED_PREFIX", "") or "")
        fixed_suffix = str(getattr(state, "SPRINT_PROMPT_FIXED_SUFFIX", "") or "")
        bundle_msg_index: Optional[int] = None
        from backend.services.llm_context import format_prompt_bundle_system_content

        if rotation_enabled and rotation_blocks and fixed_prefix:
            stable_user = "\n\n".join(part for part in (fixed_prefix, fixed_suffix) if part)
            messages[1] = {"role": "user", "content": self._build_user_content(stable_user)}
            b0 = rotation_blocks[0]
            bname0 = rotation_names[0] if rotation_names else "bundle_0"
            messages.append(
                {
                    "role": "system",
                    "content": format_prompt_bundle_system_content(bname0, b0),
                }
            )
            bundle_msg_index = 2

        def _apply_rotation_for_iteration(iteration: int) -> Optional[str]:
            if bundle_msg_index is not None:
                idx = (iteration - 1) % len(rotation_blocks)
                bundle_name = rotation_names[idx] if idx < len(rotation_names) else f"bundle_{idx}"
                rot = rotation_blocks[idx]
                messages[bundle_msg_index]["content"] = format_prompt_bundle_system_content(
                    bundle_name, rot
                )
                return bundle_name
            if not rotation_enabled or not rotation_blocks or not fixed_prefix:
                return None
            idx = (iteration - 1) % len(rotation_blocks)
            bundle_name = rotation_names[idx] if idx < len(rotation_names) else f"bundle_{idx}"
            rot = rotation_blocks[idx]
            messages[1]["content"] = "\n\n".join(
                part for part in (fixed_prefix, rot, fixed_suffix) if part
            )
            return bundle_name

        last_llm_fingerprint = ""
        self._prompt_unchanged_inject = False

        failed_tool_keys: List[Tuple[str, str]] = []
        successful_tool_keys: List[Tuple[str, str]] = []
        total_failures: List[int] = [0]
        tools_used: set[str] = set()
        task_id = state.ACTIVE_SPRINT_TASK_ID
        state.STEP_TOOL_FINGERPRINT_KEYS = []
        state.STEP_TOOL_BLOCK_KEYS = []
        if task_id:
            active_task = find_task_by_id(task_id)
            if active_task:
                self._decisions_in_prompt = min(len(active_task.get("decisions") or []), 8)
                from backend.agents.tool_fingerprints import seed_tool_keys_from_task

                seeded_success, seeded_fail = seed_tool_keys_from_task(active_task)
                from backend.services.duplicate_tool_policy import filter_tool_keys_for_in_step_seed

                successful_tool_keys.extend(filter_tool_keys_for_in_step_seed(seeded_success))
                failed_tool_keys.extend(seeded_fail)
            start_run(task_id, self.role, max_iterations=max_iterations)

        from backend.services.step_diagnostics import (
            build_live_intent,
            format_console_ollama_wait,
            format_ollama_wait_event,
            get_active_trace,
            last_tool_name_from_active_trace,
            log_event,
            set_llm_iterations_max,
        )

        set_llm_iterations_max(max_iterations)
        pending_lesson: Optional[Tuple[str, set, str]] = None
        self._consecutive_echo_count = 0
        self._context_rewinds = 0
        self._patch_recovery_paths = set()
        self._patch_recovery_read_ok = set()
        self._patch_recovery_injects = 0
        self._patch_guard_auto_read_paths: set = set()
        self._patch_write_overwrite_paths: set = set()
        self._patch_write_escalated_paths: set = set()
        self._identical_patch_fail_counts = {}
        self._text_reject_hashes: Dict[str, int] = {}
        self._forced_tool_mode = False
        self._synthetic_read_fallback_used = False
        self._synthetic_read_deadline: Optional[float] = None
        self._reflect_injects = 0
        self._runaway_abort_count = 0
        self._runaway_patch_recovery_tried = False
        self._forced_patch_step = False
        self._premature_board_blocked_step = False
        self._pending_tool_loop_recovery_inject = False
        self._tool_loop_deadlock_signaled = False
        self._board_blocked_count = 0
        self._hide_update_board_tools = False
        setattr(self, "_fix_verify_ran_this_step", False)
        self._truncation_pivot_applied = False
        from backend.services.step_read_cache import StepReadCache

        self._step_read_cache = StepReadCache()
        self._tool_batch_index = 0
        self._model_switches = 0
        # Prefer project PRIMARY_MODELS over registry init defaults.
        self.sync_role_primary_model()
        self._dev_phase_graph = None
        from backend.services.dev_phase_graph import DevPhaseGraph

        lane_for_phase = get_task_lane(task_id) if task_id else None
        if DevPhaseGraph.applies_to(role=self.role, lane=lane_for_phase):
            prior_snap = None
            steps_on_card = 0
            focus_ac_index = None
            force_patch = False
            prior_task = None
            if task_id:
                try:
                    prior_task = find_task_by_id(str(task_id))
                    if prior_task:
                        normalize_task(prior_task)
                        try:
                            from backend.services.needs_user_guard import is_lint_wall_card
                            from backend.services.sprint_speed_gates import (
                                should_force_patch_next_dev_step,
                            )

                            force_patch = should_force_patch_next_dev_step(prior_task)
                            if is_lint_wall_card(prior_task):
                                force_patch = True
                            if prior_task.get("forcePatchNextDevStep"):
                                prior_task.pop("forcePatchNextDevStep", None)
                                prior_task["forcePatchAttempted"] = True
                        except Exception:
                            force_patch = False
                        lsp = prior_task.get("lastStepProgress") or {}
                        if isinstance(lsp, dict):
                            raw_graph = lsp.get("devPhaseGraph") or lsp.get("dev_phase_graph")
                            if isinstance(raw_graph, dict) and raw_graph.get("phase"):
                                prior_snap = raw_graph
                            cp = lsp.get("cardProgress") or lsp.get("card_progress") or {}
                            if isinstance(cp, dict):
                                try:
                                    steps_on_card = int(
                                        cp.get("stepsOnCard") or cp.get("steps_on_card") or 0
                                    )
                                except (TypeError, ValueError):
                                    steps_on_card = 0
                        if not steps_on_card:
                            try:
                                # Durable Dev visits, not the resetting stuckLoops counter.
                                steps_on_card = max(
                                    0, int(prior_task.get("devStepCount") or 0) - 1
                                )
                            except (TypeError, ValueError):
                                steps_on_card = 0
                        if prior_task.get("focusMode") == "ac" and prior_task.get("focusAcIndex") is not None:
                            try:
                                focus_ac_index = int(prior_task.get("focusAcIndex"))
                            except (TypeError, ValueError):
                                focus_ac_index = None
                except Exception:
                    # Keep any prior_snap already resolved; do not wipe history on focus/stuck parse errors.
                    pass
            phase_task = prior_task if task_id else None
            self._dev_phase_graph = DevPhaseGraph.for_new_step(
                prior_snap=prior_snap,
                steps_on_card=steps_on_card,
                focus_ac_index=focus_ac_index,
                force_patch=force_patch,
                task=phase_task,
            )
            self._forced_patch_step = bool(force_patch)
            # Cycle cap: bail before burning another Ollama step on a non-converging card.
            graph = self._dev_phase_graph
            if graph is not None and getattr(graph, "phase", None) == "stuck":
                if str(getattr(graph, "prior_summary", "") or "") == "cycle_cap" or (
                    "cycle cap" in str(getattr(graph, "status_text", "") or "").lower()
                ):
                    stop_msg = (
                        f"Stopped: phase cycle cap reached (cycle {graph.cycle}). "
                        "Split the card, clarify it, or explicitly reset the Developer visit budget."
                    )
                    add_system_log(self.role, "warning", stop_msg)
                    try:
                        log_event("dev_phase_cycle_cap", f"cycle={graph.cycle}")
                    except Exception:
                        pass
                    self._log_step_exit(stop_msg, "warning")
                    self._finish_run(status="failed", error=stop_msg)
                    if task_id:
                        try:
                            from backend.services.sprint_service import _try_move_to_needs_user

                            live = find_task_by_id(str(task_id))
                            if live:
                                _try_move_to_needs_user(
                                    str(task_id),
                                    live,
                                    stop_msg,
                                    kind="phase_cycle_cap",
                                )
                        except Exception:
                            pass
                    return stop_msg
            graph = self._dev_phase_graph
            if graph is not None and getattr(graph, "forced_patch", False):
                from backend.services.dev_phase_graph import EXPLORE_NUDGE

                messages.append(
                    {
                        "role": "system",
                        "content": (
                            EXPLORE_NUDGE
                            + " This step skipped Explore because the last step exhausted "
                            "the explore budget without a write."
                        ),
                    }
                )
            if task_id:
                try:
                    from backend.services.task_spec_markdown import ensure_task_spec_for_work

                    ensure_task_spec_for_work(task_id)
                except Exception:
                    pass
            if task_id:
                try:
                    from backend.services.file_blocker import resolve_dev_edit_target_path
                    from backend.services.step_diagnostics import get_active_trace

                    trace = get_active_trace()
                    board_task = find_task_by_id(str(task_id))
                    if trace and board_task:
                        edit_target = resolve_dev_edit_target_path(board_task)
                        if edit_target:
                            trace.note_resolved_edit_target(edit_target)
                except Exception:
                    pass

        if getattr(self, "_forced_patch_step", False) and task_id:
            try:
                from backend.services.tool_llm_probe import maybe_route_backup_from_step_probe

                maybe_route_backup_from_step_probe(self, task_id)
            except Exception:
                pass

        try:
            for iteration in range(1, max_iterations + 1):
                if getattr(self, "_reset_dev_step_wall_clock", False):
                    step_started_mono = time.monotonic()
                    self._reset_dev_step_wall_clock = False
                elapsed = time.monotonic() - step_started_mono
                if max_duration_sec > 0 and elapsed >= max_duration_sec:
                    stop_msg = self._step_timeout_message(max_duration_sec)
                    add_system_log(self.role, "warning", stop_msg)
                    self._log_step_exit(stop_msg, "warning")
                    if max_step_duration_sec is not None:
                        try:
                            from backend import state as _state

                            _state.DEV_STEP_INTRASTEP_WALL = True
                            log_event(
                                "dev_step_wall_abort",
                                f"{elapsed:.0f}s>{max_duration_sec}s",
                            )
                        except Exception:
                            log_event("step_timeout", stop_msg)
                    else:
                        log_event("step_timeout", stop_msg)
                    try:
                        from backend.services.phone_notify import notify_if_enabled

                        notify_if_enabled(
                            "step_timeout",
                            "Agent step timed out",
                            f"{self.role}: {stop_msg[:400]}",
                            task_id=task_id,
                        )
                    except Exception:
                        pass
                    self._finish_run(status="failed", error=stop_msg)
                    pending_lesson = ("step_timeout", set(tools_used), stop_msg)
                    return stop_msg
                if (
                    getattr(self, "_synthetic_read_deadline", None)
                    and time.monotonic() > float(self._synthetic_read_deadline)
                ):
                    stop_msg = (
                        "Stopped: step stall after synthetic read recovery "
                        "(no LLM progress within 5 min)."
                    )
                    add_system_log(self.role, "warning", stop_msg)
                    self._log_step_exit(stop_msg, "warning")
                    log_event("step_stall_watchdog", stop_msg)
                    self._finish_run(status="failed", error=stop_msg)
                    pending_lesson = ("step_timeout", set(tools_used), stop_msg)
                    return stop_msg
                if max_tool_calls > 0 and self._step_tool_call_count >= max_tool_calls:
                    stop_msg = (
                        f"Stopped: tool call budget reached ({self._step_tool_call_count}/"
                        f"{max_tool_calls}) — raise maxToolCallsPerStep or split the card."
                    )
                    add_system_log(self.role, "warning", stop_msg)
                    self._log_step_exit(stop_msg, "warning")
                    log_event("tool_budget_exhausted", stop_msg)
                    self._finish_run(status="failed", error=stop_msg)
                    pending_lesson = ("tool_budget_exhausted", set(tools_used), stop_msg)
                    return stop_msg
                if task_id and is_task_done(task_id) and not state.ALLOW_DONE_RETRY:
                    stop_msg = "Stopped: task already Done"
                    add_system_log(self.role, "info", stop_msg)
                    self._log_step_exit(stop_msg, "info")
                    self._finish_run(status="completed")
                    pending_lesson = ("task_done", set(tools_used), stop_msg)
                    return stop_msg
                intent = build_live_intent(
                    phase="thinking",
                    iteration=iteration,
                    max_iterations=max_iterations,
                )
                phase_graph = getattr(self, "_dev_phase_graph", None)
                if phase_graph is not None:
                    intent = f"{phase_graph.label()} · {intent}"
                bundle_name = _apply_rotation_for_iteration(iteration)
                from backend.services.llm_context import maybe_inject_unchanged_prompt_progress

                if iteration == 1 and task_id:
                    from backend.services.step_recap import append_step_goal_anchor_if_enabled

                    append_step_goal_anchor_if_enabled(
                        messages,
                        agent_role=self.role,
                        task_id=task_id,
                    )
                last_llm_fingerprint, injected = maybe_inject_unchanged_prompt_progress(
                    messages,
                    iteration=iteration,
                    last_fingerprint=last_llm_fingerprint,
                )
                self._prompt_unchanged_inject = injected
                if injected:
                    add_system_log(
                        self.role,
                        "info",
                        f"Prompt unchanged vs iter {iteration - 1} — injected step progress summary",
                    )
                self._current_prompt_section = bundle_name
                self._publish_work_progress(
                    task_id=task_id,
                    intent=intent,
                    status=f"LLM iter {iteration}/{max_iterations}",
                    iteration=iteration,
                    max_iterations=max_iterations,
                    run_status="thinking",
                    clear_tool=True,
                    publish_activity_event=True,
                    prompt_section=bundle_name,
                )
                add_system_log(
                    self.role,
                    "info",
                    f"LLM iteration {iteration}/{max_iterations}",
                )
                try:
                    from backend.services.harness_events import emit_turn_start

                    emit_turn_start(
                        iteration=iteration,
                        max_iterations=max_iterations,
                        agent=self.role,
                    )
                except Exception:
                    pass
                from backend.services.llm_context import prune_messages_if_needed

                self._inject_tool_loop_deadlock_recovery(messages, task_id)
                prune_messages_if_needed(messages)
                from backend.services.agent_efficiency import max_tools_per_llm_turn

                model_in_use = self._apply_phase_model_routing()
                phase_for_cap = None
                phase_graph_live = getattr(self, "_dev_phase_graph", None)
                if phase_graph_live is not None:
                    phase_for_cap = getattr(phase_graph_live, "phase", None)
                turn_cap = max_tools_per_llm_turn(phase=phase_for_cap)
                phase_budget = (
                    phase_graph_live.label() if phase_graph_live is not None else ""
                )
                await_intent = build_live_intent(
                    phase="awaiting_ollama",
                    iteration=iteration,
                    max_iterations=max_iterations,
                    model=str(model_in_use or ""),
                )
                await_intent = (
                    f"{await_intent} · tools this turn ≤{turn_cap}"
                    + (f" · {phase_budget}" if phase_budget else "")
                )[:220]
                self._publish_work_progress(
                    task_id=task_id,
                    intent=await_intent,
                    status=await_intent,
                    iteration=iteration,
                    max_iterations=max_iterations,
                    run_status="thinking",
                )
                add_system_log(
                    self.role,
                    "info",
                    f"Waiting for model (Ollama) — iter {iteration}/{max_iterations}, "
                    f"model={model_in_use} num_ctx={self._chat_options().get('num_ctx')} "
                    f"keep_alive={get_workflow_settings().get('ollamaKeepAlive', '30m')} "
                    f"tools/turn≤{turn_cap} "
                    f"(LLM call in flight)",
                )
                log_event(
                    "ollama_wait",
                    format_ollama_wait_event(
                        iteration=iteration,
                        max_iterations=max_iterations,
                        model=str(model_in_use or ""),
                        elapsed_sec=0,
                        last_tool=last_tool_name_from_active_trace(),
                    ),
                )
                ollama_started = time.time()
                ollama_wait_done = threading.Event()

                def _tick_ollama_wait() -> None:
                    while not ollama_wait_done.wait(15):
                        elapsed = int(time.time() - ollama_started)
                        last_tool = last_tool_name_from_active_trace()
                        wait_msg = format_ollama_wait_event(
                            iteration=iteration,
                            max_iterations=max_iterations,
                            model=str(model_in_use or self.model or ""),
                            elapsed_sec=elapsed,
                            last_tool=last_tool,
                        )
                        log_event("ollama_wait", wait_msg)
                        add_system_log(
                            self.role,
                            "info",
                            format_console_ollama_wait(
                                elapsed_sec=elapsed,
                                iteration=iteration,
                                max_iterations=max_iterations,
                                last_tool=last_tool,
                            ),
                        )
                        tick_intent = build_live_intent(
                            phase="awaiting_ollama",
                            iteration=iteration,
                            max_iterations=max_iterations,
                            model=str(model_in_use or self.model or ""),
                            elapsed_sec=elapsed,
                        )
                        tick_intent = (
                            f"{tick_intent} · tools this turn ≤{turn_cap}"
                            + (f" · {phase_budget}" if phase_budget else "")
                        )[:220]
                        self._publish_work_progress(
                            task_id=task_id,
                            intent=tick_intent,
                            status=tick_intent,
                            iteration=iteration,
                            max_iterations=max_iterations,
                            run_status="thinking",
                            ollama_wait_sec=elapsed,
                            ollama_wait_max_sec=int(self._ollama_timeout_sec()),
                        )

                ticker = threading.Thread(
                    target=_tick_ollama_wait,
                    name="ollama-wait-ticker",
                    daemon=True,
                )
                ticker.start()
                active_tools = tools
                if getattr(self, "_forced_tool_mode", False):
                    allowed = frozenset({"apply_patch", "write_file", "read_file"})
                    active_tools = [
                        t
                        for t in (tools or [])
                        if isinstance(t, dict)
                        and str((t.get("function") or {}).get("name") or "") in allowed
                    ]
                elif self.role == "Developer":
                    from backend.services.dev_tool_loop_recovery import filter_developer_step_tools

                    active_tools = filter_developer_step_tools(list(tools or []), task_id)
                    if getattr(self, "_hide_update_board_tools", False):
                        active_tools = [
                            t
                            for t in active_tools
                            if isinstance(t, dict)
                            and str((t.get("function") or {}).get("name") or "") != "update_board"
                        ]
                try:
                    response = self._chat(
                        messages,
                        tools=active_tools or None,
                        iteration=iteration,
                        task_id=task_id,
                    )
                finally:
                    ollama_wait_done.set()
                ollama_duration_ms = int((time.time() - ollama_started) * 1000)
                from backend.services.step_diagnostics import log_ollama_call

                if response is not None:
                    self._synthetic_read_deadline = None

                if response is None:
                    err_type = getattr(self, "_last_chat_error_type", None) or "other"
                    err_detail = str(
                        getattr(self, "_last_chat_error", None)
                        or err_type
                        or "chat returned no response"
                    )
                    if not getattr(self, "_chat_attempts_logged", False):
                        log_ollama_call(
                            iteration,
                            duration_ms=ollama_duration_ms,
                            error=err_detail[:200],
                            error_type=err_type,
                        )
                    if self.role == "Developer" and err_type == "runaway_generation":
                        pending_rec = getattr(self, "_patch_recovery_paths", None) or set()
                        read_ok_rec = getattr(self, "_patch_recovery_read_ok", None) or set()
                        needs_read_rec = [
                            p for p in pending_rec if p and p not in read_ok_rec
                        ]
                        iter1_recover = (
                            iteration == 1
                            and not getattr(self, "_runaway_iter1_recovery_tried", False)
                        )
                        patch_recover = bool(needs_read_rec) and not getattr(
                            self, "_runaway_patch_recovery_tried", False
                        )
                        if iter1_recover or patch_recover:
                            if iter1_recover:
                                self._runaway_iter1_recovery_tried = True
                            if patch_recover:
                                self._runaway_patch_recovery_tried = True
                            from backend.services.agent_efficiency import forced_tool_num_predict

                            self._forced_tool_mode = True
                            self._step_num_predict = forced_tool_num_predict()
                            try:
                                log_event(
                                    "forced_tool_mode",
                                    "runaway recovery"
                                    + (" patch_pending" if patch_recover else " iter1"),
                                )
                            except Exception:
                                pass
                            try:
                                from backend.services.sprint_service import _should_slim_dev_prompt

                                board_task = find_task_by_id(str(task_id)) if task_id else None
                                if board_task and _should_slim_dev_prompt(board_task):
                                    slim_ctx = min(self._effective_num_ctx(), 5120)
                                    self._step_num_ctx = slim_ctx
                            except Exception:
                                pass
                            from backend.services.patch_recovery import normalize_recovery_path

                            target = ""
                            if patch_recover and needs_read_rec:
                                target = normalize_recovery_path(str(needs_read_rec[0]))
                            if not target:
                                target = self._resolve_text_reject_target_path(task_id)
                            auto_done = getattr(self, "_patch_guard_auto_read_paths", None) or set()
                            allow_synthetic = bool(target) and target not in auto_done
                            if allow_synthetic and (
                                patch_recover
                                or not getattr(self, "_synthetic_read_fallback_used", False)
                            ):
                                if not patch_recover:
                                    self._synthetic_read_fallback_used = True
                                if self._execute_synthetic_read_fallback(
                                    messages,
                                    task_id=task_id,
                                    target=target,
                                    tools_used=tools_used,
                                ):
                                    if patch_recover:
                                        auto_done.add(target)
                                        self._patch_guard_auto_read_paths = auto_done
                                        from types import SimpleNamespace

                                        from backend.services.patch_recovery import (
                                            apply_batch_to_recovery_state,
                                        )

                                        pending_paths = (
                                            getattr(self, "_patch_recovery_paths", None) or set()
                                        )
                                        read_ok_paths = (
                                            getattr(self, "_patch_recovery_read_ok", None) or set()
                                        )
                                        pending_paths, read_ok_paths = apply_batch_to_recovery_state(
                                            pending_paths,
                                            read_ok_paths,
                                            [
                                                (
                                                    "read_file",
                                                    {"path": target},
                                                    SimpleNamespace(success=True),
                                                )
                                            ],
                                        )
                                        self._patch_recovery_paths = pending_paths
                                        self._patch_recovery_read_ok = read_ok_paths
                                    self._continue_after_synthetic_read(
                                        messages,
                                        target=target,
                                        plan_rejection_message=_PLAN_REJECTION_MESSAGE,
                                    )
                                    continue
                    outcome = self._outcome_for_failed_chat(err_type, err_detail)
                    if outcome == "SIMULATION_FALLBACK":
                        self._log_step_exit("LLM provider unreachable — SIMULATION_FALLBACK", "warning")
                        pending_lesson = ("ollama_unavailable", set(tools_used), "SIMULATION_FALLBACK")
                    else:
                        self._log_step_exit(outcome, "error")
                        pending_lesson = ("llm_call_failed", set(tools_used), outcome)
                    self._finish_run(status="failed", error=outcome)
                    return outcome

                message = response.message
                native_tool_calls_before_recovery = bool(message.tool_calls)
                recovered_tool_names, message, tool_recovery_source = apply_tool_call_recovery(
                    message, self.registry.tool_names()
                )
                tool_recovery_attempted = (
                    not native_tool_calls_before_recovery
                    and bool((getattr(message, "content", None) or "").strip())
                )
                if recovered_tool_names:
                    add_system_log(
                        self.role,
                        "info",
                        f"Recovered tool calls from fenced/quoted content: {recovered_tool_names}",
                    )
                    log_event(
                        "tool_calls_recovered_from_content",
                        ", ".join(recovered_tool_names),
                    )
                    trace = get_active_trace()
                    if trace:
                        trace.note_markdown_tool_recovery(
                            native_before=native_tool_calls_before_recovery,
                            recovered_count=len(recovered_tool_names),
                        )
                    if (
                        self.role == "Developer"
                        and iteration == 1
                        and not native_tool_calls_before_recovery
                        and ollama_duration_ms > 20_000
                        and not getattr(self, "_markdown_native_retry_used", False)
                    ):
                        self._markdown_native_retry_used = True
                        try:
                            log_event(
                                "markdown_recovery_slow_retry",
                                f"{ollama_duration_ms}ms — native-only retry",
                            )
                        except Exception:
                            pass
                        messages.append(
                            {
                                "role": "assistant",
                                "content": (message.content or "")[:4000],
                            }
                        )
                        messages.append(
                            {"role": "system", "content": _DEV_NATIVE_TOOLS_HINT},
                        )
                        continue
                    if (
                        iteration == 1
                        and self.role == "Developer"
                        and not native_tool_calls_before_recovery
                    ):
                        try:
                            log_event(
                                "backup_model_skipped_recovery_ok",
                                ", ".join(recovered_tool_names)[:240],
                            )
                        except Exception:
                            pass
                    from backend.services.llm_decision_trace import (
                        build_decision_trace as _build_dt,
                        decision_trace_enabled as _dt_on,
                    )
                    from backend.services.llm_debug_log import amend_llm_log_entry as _amend_llm

                    if _dt_on():
                        _amend_llm(
                            task_id,
                            iteration,
                            decision_trace=_build_dt(
                                outcome="recovered_from_markdown",
                                detail=f"Parsed tool calls from assistant text: {', '.join(recovered_tool_names)}",
                            ),
                        )
                tool_call_names = (
                    [tc.function.name for tc in message.tool_calls]
                    if message.tool_calls
                    else []
                )
                text_chars = len((message.content or "").strip())
                if tool_call_names:
                    add_system_log(
                        self.role,
                        "info",
                        f"Ollama responded in {ollama_duration_ms}ms — tools={tool_call_names}",
                    )
                else:
                    add_system_log(
                        self.role,
                        "info",
                        f"Ollama responded in {ollama_duration_ms}ms — text={text_chars} chars",
                    )
                usage = getattr(self, "_last_token_usage", None) or {}
                log_ollama_call(
                    iteration,
                    duration_ms=ollama_duration_ms,
                    tool_calls=tool_call_names,
                    text_chars=text_chars,
                    prompt_tokens=int(usage.get("promptTokens") or 0),
                    eval_tokens=int(usage.get("evalTokens") or 0),
                    total_tokens=int(usage.get("totalTokens") or 0),
                    tokens_reported=bool(usage.get("tokensReported")),
                    num_predict=usage.get("numPredict"),
                    num_ctx=usage.get("numCtx"),
                    done_reason=usage.get("doneReason"),
                    prompt_eval_ms=usage.get("promptEvalMs"),
                    eval_ms=usage.get("evalMs"),
                    native_tool_calls=bool(tool_call_names) and not bool(recovered_tool_names),
                    model_used=str(self.model or model_in_use or ""),
                    tool_call_recovery_attempted=tool_recovery_attempted,
                    tool_call_recovery_source=tool_recovery_source or "",
                )
                try:
                    from backend.services.harness_events import emit_turn_end, emit_usage_delta
                    from backend.services.step_diagnostics import get_active_trace

                    emit_turn_end(
                        iteration=iteration,
                        max_iterations=max_iterations,
                        tool_calls=tool_call_names,
                        text_chars=text_chars,
                    )
                    trace = get_active_trace()
                    static_tok = None
                    dynamic_tok = None
                    if trace is not None:
                        static_tok = getattr(trace, "prompt_tokens_static_at_first_call", None)
                        dynamic_tok = getattr(trace, "prompt_tokens_dynamic_at_first_call", None)
                    emit_usage_delta(
                        iteration=iteration,
                        prompt_tokens=int(usage.get("promptTokens") or 0),
                        eval_tokens=int(usage.get("evalTokens") or 0),
                        total_tokens=int(usage.get("totalTokens") or 0),
                        prompt_tokens_static=static_tok,
                        prompt_tokens_dynamic=dynamic_tok,
                        done_reason=str(usage.get("doneReason") or "") or None,
                        model=str(self.model or model_in_use or "") or None,
                    )
                except Exception:
                    pass
                if (
                    self.role == "Developer"
                    and not tool_call_names
                    and str(usage.get("doneReason") or "").lower() in ("length", "max_tokens")
                ):
                    self._pivot_truncation_without_tools(messages, task_id=task_id)
                if (
                    self.role == "Developer"
                    and not getattr(self, "_skip_cutoff_summary", False)
                    and not getattr(self, "_cutoff_summarized", False)
                ):
                    done_r = str(usage.get("doneReason") or "")
                    partial = (message.content or "").strip()
                    if partial and not tool_call_names:
                        try:
                            from backend.services.card_ledger import (
                                is_length_cutoff,
                                summarize_truncated_generation,
                            )

                            if is_length_cutoff(done_r):
                                live = find_task_by_id(task_id or "") if task_id else None
                                if live:
                                    summarize_truncated_generation(
                                        self,
                                        live,
                                        partial_text=partial,
                                        done_reason=done_r,
                                    )
                        except Exception:
                            pass
                from backend.services.llm_decision_trace import (
                    build_decision_trace,
                    decision_trace_enabled,
                )
                from backend.services.llm_debug_log import amend_llm_log_entry
                from backend.services.llm_echo_guard import (
                    ECHO_REJECTION_MESSAGE,
                    detect_tool_output_echo,
                )

                if self.role == "Product Owner" and task_id:
                    from backend.services.po_clarification import (
                        PLAN_OUTLINE_MAX_CAP_CONTINUES,
                        PLAN_OUTLINE_TRUNCATED_RETRY_MESSAGE,
                        PO_NUM_PREDICT_BUMP,
                        PO_TRUNCATED_RETRY_MESSAGE,
                        PO_TRUNCATED_STOP,
                        po_turn_hit_generation_cap,
                    )
                    from backend.services.workflow_settings import plan_outline_num_predict

                    usage = getattr(self, "_last_token_usage", None) or {}
                    outline_step = bool(getattr(self, "_plan_outline_no_tools", False))
                    hit_cap = po_turn_hit_generation_cap(
                        eval_tokens=int(usage.get("evalTokens") or 0),
                        num_predict=getattr(self, "_step_num_predict", None),
                        tool_names=tool_call_names,
                        content=message.content or "",
                    )
                    if hit_cap and outline_step:
                        partial = (message.content or "").strip()
                        if partial:
                            self._plan_outline_partial_parts.append(partial)
                        continues = int(getattr(self, "_po_outline_cap_continues", 0) or 0)
                        if continues < PLAN_OUTLINE_MAX_CAP_CONTINUES:
                            self._po_outline_cap_continues = continues + 1
                            target = plan_outline_num_predict(get_workflow_settings())
                            current = int(getattr(self, "_step_num_predict", 0) or 0)
                            self._step_num_predict = max(current, target)
                            if partial:
                                messages.append({"role": "assistant", "content": partial})
                            messages.append(
                                {
                                    "role": "system",
                                    "content": PLAN_OUTLINE_TRUNCATED_RETRY_MESSAGE,
                                }
                            )
                            add_system_log(
                                self.role,
                                "warning",
                                f"Plan outline hit num_predict cap — continuing markdown "
                                f"({self._po_outline_cap_continues}/{PLAN_OUTLINE_MAX_CAP_CONTINUES}), "
                                f"num_predict={self._step_num_predict}",
                            )
                            log_event(
                                "plan_outline_cap_continue",
                                f"continue={self._po_outline_cap_continues}",
                            )
                            continue
                        merged = "".join(self._plan_outline_partial_parts)
                        if merged.strip():
                            message.content = merged
                            self._plan_outline_partial_parts = []
                            hit_cap = False
                        else:
                            add_system_log(self.role, "warning", PO_TRUNCATED_STOP)
                            self._log_step_exit(PO_TRUNCATED_STOP, "warning")
                            self._finish_run(status="failed", error=PO_TRUNCATED_STOP)
                            pending_lesson = (
                                "po_generation_truncated",
                                set(tools_used),
                                PO_TRUNCATED_STOP,
                            )
                            return PO_TRUNCATED_STOP
                    elif hit_cap:
                        if not getattr(self, "_po_num_predict_bumped", False):
                            self._po_num_predict_bumped = True
                            current = int(getattr(self, "_step_num_predict", 0) or 0)
                            self._step_num_predict = max(current * 2, int(PO_NUM_PREDICT_BUMP))
                            messages.append(
                                {"role": "system", "content": PO_TRUNCATED_RETRY_MESSAGE}
                            )
                            add_system_log(
                                self.role,
                                "warning",
                                f"PO generation hit num_predict cap — retrying with "
                                f"num_predict={self._step_num_predict}",
                            )
                            log_event(
                                "po_num_predict_bump",
                                f"num_predict={self._step_num_predict}",
                            )
                            continue
                        add_system_log(self.role, "warning", PO_TRUNCATED_STOP)
                        self._log_step_exit(PO_TRUNCATED_STOP, "warning")
                        self._finish_run(status="failed", error=PO_TRUNCATED_STOP)
                        pending_lesson = (
                            "po_generation_truncated",
                            set(tools_used),
                            PO_TRUNCATED_STOP,
                        )
                        return PO_TRUNCATED_STOP

                if message.tool_calls:
                    self._step_tool_call_count += len(tool_call_names)
                    self._consecutive_echo_count = 0
                    if decision_trace_enabled():
                        amend_llm_log_entry(
                            task_id,
                            iteration,
                            decision_trace=build_decision_trace(
                                outcome="tool_calls",
                                detail=f"Model invoked: {', '.join(tool_call_names)}",
                                tools_considered=list(self.registry.tool_names()),
                            ),
                        )
                    early_stop = self._process_tool_calls(
                        message,
                        messages,
                        user_prompt,
                        failed_tool_keys,
                        successful_tool_keys,
                        total_failures,
                        max_tool_failures,
                        iteration=iteration,
                        max_iterations=max_iterations,
                        tools_used=tools_used,
                    )
                    if early_stop == _SYNTHETIC_READ_CONTINUE:
                        continue
                    if early_stop:
                        reason = "tool_failure_stop"
                        low = early_stop.lower()
                        if "duplicate" in low or "same args" in low:
                            reason = "duplicate_tool"
                        elif (
                            "po clarification" in low
                            or "already in" in low
                            or "update_board skipped" in low
                        ):
                            reason = (
                                "po_clarification_incomplete"
                                if "stays in needs po" in low or "missing" in low
                                else "po_clarified"
                            )
                            self._finish_run(
                                status="completed" if reason == "po_clarified" else "failed"
                            )
                            pending_lesson = (reason, set(tools_used), early_stop)
                            return early_stop
                        elif "approval" in low:
                            reason = "awaiting_approval"
                        elif "explore tool budget" in low:
                            reason = "explore_budget_exhausted"
                        elif "patch tool budget" in low:
                            reason = "patch_budget_exhausted"
                        elif "files already written this step" in low:
                            reason = "max_iterations_after_writes"
                        if reason in ("duplicate_tool", "explore_budget_exhausted"):
                            self._mark_force_patch_next_dev_step(reason)
                        pending_lesson = (reason, set(tools_used), early_stop)
                        return early_stop
                    if task_id and is_task_done(task_id) and not state.ALLOW_DONE_RETRY:
                        stop_msg = "Stopped: task already Done"
                        add_system_log(self.role, "info", stop_msg)
                        self._log_step_exit(stop_msg, "info")
                        self._finish_run(status="completed")
                        pending_lesson = ("task_done", set(tools_used), stop_msg)
                        return stop_msg
                    if self.role == "Product Owner" and task_id:
                        po_done = self._maybe_finish_po_clarification(
                            task_id,
                            unwrap_llm_text((message.content or "")).strip(),
                            tools_used,
                        )
                        if po_done:
                            pending_lesson = ("po_clarified", set(tools_used), po_done)
                            return po_done
                    continue

                content = unwrap_llm_text((message.content or "")).strip()
                if getattr(self, "_plan_outline_no_tools", False):
                    parts = list(getattr(self, "_plan_outline_partial_parts", None) or [])
                    if parts:
                        tail = content
                        content = ("".join(parts) + tail).strip()
                        self._plan_outline_partial_parts = []
                echo_hit = detect_tool_output_echo(content, messages) if content else None
                if echo_hit and echo_hit.is_echo:
                    self._consecutive_echo_count = int(getattr(self, "_consecutive_echo_count", 0)) + 1
                    ws_echo = get_workflow_settings()
                    stop_after = max(1, int(ws_echo.get("toolOutputEchoStopAfter") or 2))
                    detail = echo_hit.reason or "Assistant repeated prior tool output"
                    add_system_log(
                        self.role,
                        "warning",
                        f"Tool output echo ({self._consecutive_echo_count}/{stop_after}): {detail}",
                    )
                    log_event("tool_output_echo", detail[:240])
                    if decision_trace_enabled():
                        amend_llm_log_entry(
                            task_id,
                            iteration,
                            decision_trace=build_decision_trace(
                                outcome="tool_output_echo",
                                detail=detail,
                                rejection="echo_of_tool_output",
                            ),
                            echo_detected=True,
                        )
                    if self._consecutive_echo_count >= stop_after:
                        stop_msg = (
                            f"Stopped: model repeated tool output {self._consecutive_echo_count} times "
                            "instead of calling edit tools."
                        )
                        add_system_log(self.role, "warning", stop_msg)
                        self._log_step_exit(stop_msg, "warning")
                        log_event("tool_output_echo_stop", stop_msg)
                        self._finish_run(status="failed", error=stop_msg)
                        pending_lesson = ("tool_output_echo", set(tools_used), stop_msg)
                        return stop_msg
                    messages.append({"role": "system", "content": ECHO_REJECTION_MESSAGE})
                    phase_stop = self._maybe_stop_after_dev_phase_nudge(tools_used)
                    if phase_stop:
                        pending_lesson = (
                            phase_stop[0],
                            set(tools_used),
                            phase_stop[1],
                        )
                        return phase_stop[1]
                    continue

                if content:
                    self._consecutive_echo_count = 0

                if content and _po_step_should_reject_text_only(content, tools_used, task_id):
                    if task_id and is_task_done(task_id) and not state.ALLOW_DONE_RETRY:
                        stop_msg = "Stopped: task already Done"
                        add_system_log(self.role, "info", stop_msg)
                        self._log_step_exit(stop_msg, "info")
                        self._finish_run(status="completed")
                        return stop_msg
                    if iteration >= max_iterations:
                        add_system_log(
                            self.role,
                            "warning",
                            "PO returned idle/onboarding text after exploration tools — max iterations.",
                        )
                        self._finish_run(status="failed", error=content[:300])
                        return content or "Task completed."
                    messages.append({"role": "assistant", "content": content})
                    add_system_log(
                        self.role,
                        "warning",
                        "PO idle or non-action text rejected — tool results are already in context; "
                        f"continuing to iter {min(iteration + 1, max_iterations)}/{max_iterations}.",
                    )
                    log_event("po_idle_rejected", content[:200])
                    messages.append(
                        {
                            "role": "system",
                            "content": _po_rejection_system_message(content, task_id),
                        }
                    )
                    continue

                if (
                    self.role == "Product Owner"
                    and task_id
                    and content
                    and _looks_like_po_work_product(content)
                ):
                    from backend.services.sprint_service import is_planning_task_id

                    if is_planning_task_id(task_id):
                        pass
                    else:
                        po_done = self._maybe_finish_po_clarification(
                            task_id, content, tools_used
                        )
                        if po_done:
                            if task_id:
                                record_task_transcript(
                                    task_id,
                                    "assistant",
                                    content,
                                    agent=self.role,
                                )
                            pending_lesson = ("po_clarified", set(tools_used), po_done)
                            return po_done

                if content and _dev_step_needs_more_tools(tools_used, task_id):
                    if task_id and is_task_done(task_id) and not state.ALLOW_DONE_RETRY:
                        stop_msg = "Stopped: task already Done"
                        add_system_log(self.role, "info", stop_msg)
                        self._log_step_exit(stop_msg, "info")
                        self._finish_run(status="completed")
                        return stop_msg
                    if iteration >= max_iterations:
                        max_msg = "Max tool iterations reached without completing the task."
                        add_system_log(
                            self.role,
                            "warning",
                            "Model returned text-only on final iteration (not a tool). "
                            "Not saved to backlog or memory — apply_patch required.",
                        )
                        log_event("text_rejected", content[:200])
                        write_tools = tools_used & {"write_file", "apply_patch"}
                        if tools_used and not write_tools:
                            tool_list = ", ".join(sorted(tools_used))
                            add_system_log(
                                self.role,
                                "warning",
                                f"Step ended after tools ({tool_list}) with no write_file or apply_patch",
                            )
                        add_system_log(
                            self.role,
                            "info",
                            f"Step exit: max_iterations tools=[{', '.join(sorted(tools_used)) or 'none'}]",
                        )
                        log_event("max_iterations", max_msg)
                        from backend.services.step_diagnostics import (
                            build_step_progress,
                            store_step_progress,
                        )

                        store_step_progress(
                            build_step_progress(
                                task_id=task_id,
                                iterations_used=iteration,
                                iterations_max=max_iterations,
                                tools_used=tools_used,
                                failed_tool_keys=failed_tool_keys,
                                model_switches=int(getattr(self, "_model_switches", 0) or 0),
                            )
                        )
                        self._log_step_exit(max_msg, "warning")
                        self._finish_run(status="failed", error=max_msg)
                        pending_lesson = ("max_iterations", set(tools_used), max_msg)
                        return max_msg

                    messages.append({"role": "assistant", "content": content})

                    trace = get_active_trace()
                    plan_n = (trace.plan_rejections if trace else 0) + (
                        1 if _looks_like_plan_response(content) else 0
                    )
                    text_n = (trace.text_rejections if trace else 0) + (
                        0 if _looks_like_plan_response(content) else 1
                    )
                    next_iter = min(iteration + 1, max_iterations)
                    if _looks_like_plan_response(content):
                        add_system_log(
                            self.role,
                            "warning",
                            f"Plan-only response rejected ({plan_n} plan / {text_n} text rejections) — "
                            f"continuing to iter {next_iter}/{max_iterations}. "
                            "Text is not a tool, backlog item, or memory entry.",
                        )
                        log_event("plan_rejected", content[:200])
                        reject_label = "plan-only"
                    else:
                        add_system_log(
                            self.role,
                            "warning",
                            f"Text-only response rejected ({plan_n} plan / {text_n} text rejections) — "
                            f"continuing to iter {next_iter}/{max_iterations}. "
                            "Not saved to backlog or memory — apply_patch required.",
                        )
                        log_event("text_rejected", content[:200])
                        reject_label = "text-only"
                    if self.role == "Developer":
                        from backend.services.agent_efficiency import dev_text_reject_num_predict

                        self._step_num_predict = dev_text_reject_num_predict(ws)
                    forced_patch_step = bool(getattr(self, "_forced_patch_step", False))
                    slim_recovery = self._is_slim_recovery_step(task_id)
                    from backend.services.dev_refusal_triage import (
                        AUTHORIZED_CODEGEN_SYSTEM,
                        classify_dev_text_refusal,
                        fast_stop_refusal_class,
                    )

                    refusal_class = (
                        classify_dev_text_refusal(content)
                        if reject_label == "text-only"
                        else "none"
                    )
                    fast_refusal = fast_stop_refusal_class(refusal_class)
                    safety_refusal = refusal_class == "safety_refusal"
                    if fast_refusal and not getattr(self, "_safety_refusal_cap_applied", False):
                        self._safety_refusal_cap_applied = True
                        messages.append(
                            {"role": "system", "content": AUTHORIZED_CODEGEN_SYSTEM}
                        )
                        if refusal_class == "meta_refusal":
                            target = self._resolve_text_reject_target_path(task_id)
                            detox = (
                                "=== TOOL POLICY (current step) ===\n"
                                "Earlier failure messages in this thread are historical — "
                                "they are NOT reasons to refuse. Your next message MUST be tool calls only: "
                                "read_file on the edit target, then apply_patch (or write_file when overwrite is allowed).\n"
                            )
                            if target:
                                detox += f"Edit target: `{target}`.\n"
                            messages.append({"role": "system", "content": detox})
                        try:
                            trace = get_active_trace()
                            if trace:
                                trace.note_text_refusal(refusal_class, content[:120])
                        except Exception:
                            pass
                    early_meta_stop = False
                    if fast_refusal and refusal_class == "meta_refusal" and task_id:
                        live_task = find_task_by_id(str(task_id))
                        if live_task:
                            from backend.services.dev_refusal_triage import (
                                policy_refusal_defer_recommended,
                            )

                            early_meta_stop = policy_refusal_defer_recommended(live_task)
                    if fast_refusal and (
                        text_n >= 2
                        or iteration >= 2
                        or (early_meta_stop and text_n >= 1)
                    ):
                        stopped = self._stop_safety_refusal_or_park(
                            task_id,
                            text_n=text_n,
                            content=content,
                            tools_used=tools_used,
                            refusal_class=refusal_class,
                        )
                        if stopped:
                            pending_lesson = ("text_rejection_loop", set(tools_used), stopped)
                            return stopped
                    dev_text_reject = reject_label == "text-only" and self.role == "Developer"
                    text_reject_hash = ""
                    text_reject_dup = False
                    if reject_label == "text-only" and content and not fast_refusal:
                        text_reject_hash = hashlib.sha256(
                            content.encode("utf-8", errors="replace")
                        ).hexdigest()[:16]
                        hashes = getattr(self, "_text_reject_hashes", {}) or {}
                        hashes[text_reject_hash] = int(hashes.get(text_reject_hash) or 0) + 1
                        self._text_reject_hashes = hashes
                        text_reject_dup = hashes[text_reject_hash] >= 2
                        try:
                            trace = get_active_trace()
                            if trace:
                                trace.note_text_reject_hash(
                                    text_reject_hash,
                                    int(hashes[text_reject_hash]),
                                )
                        except Exception:
                            pass
                        if text_reject_dup:
                            try:
                                log_event(
                                    "identical_text_reject",
                                    f"hash={text_reject_hash} count={hashes[text_reject_hash]}",
                                )
                            except Exception:
                                pass
                    if dev_text_reject:
                        if text_n == 1:
                            if forced_patch_step:
                                self._maybe_switch_backup_on_forced_patch_refusal(
                                    task_id=task_id,
                                    plan_n=plan_n,
                                    text_n=text_n,
                                    reason="forced-patch Developer text-only reject",
                                    content=content,
                                )
                            elif fast_refusal:
                                self._maybe_switch_backup_on_first_refusal(
                                    task_id=task_id,
                                    plan_n=plan_n,
                                    text_n=text_n,
                                    reason=f"first Developer {refusal_class} refusal",
                                )
                            else:
                                self._maybe_switch_backup_on_text_reject(
                                    task_id=task_id,
                                    plan_n=plan_n,
                                    text_n=text_n,
                                    reason="first Developer text-only reject",
                                    content=content,
                                )
                        elif text_reject_dup and not fast_refusal:
                            self._maybe_switch_backup_on_identical_text(
                                task_id=task_id,
                                plan_n=plan_n,
                                text_n=text_n,
                                reason=f"identical text apology hash={text_reject_hash}",
                            )
                        min_park = 1 if fast_refusal else 2
                        skip_park_for_backup = (
                            getattr(self, "_mid_step_backup_switched", False) and text_n <= 2
                        )
                        if (
                            text_n >= min_park
                            and not skip_park_for_backup
                            and self._text_rejection_park_allowed(task_id)
                        ):
                            parked = self._try_park_text_rejection_loop(
                                task_id,
                                text_n=text_n,
                                content=content,
                                tools_used=tools_used,
                            )
                            if parked:
                                pending_lesson = ("text_rejection_loop", set(tools_used), parked)
                                return parked
                        target = self._resolve_text_reject_target_path(task_id)
                        if target and not getattr(self, "_synthetic_read_fallback_used", False):
                            if forced_patch_step or slim_recovery or fast_refusal:
                                self._synthetic_read_fallback_used = True
                                if self._execute_synthetic_read_fallback(
                                    messages,
                                    task_id=task_id,
                                    target=target,
                                    tools_used=tools_used,
                                ):
                                    self._continue_after_synthetic_read(
                                        messages,
                                        target=target,
                                        plan_rejection_message=_PLAN_REJECTION_MESSAGE,
                                    )
                                    continue
                    forced_tool_threshold = 1 if dev_text_reject or forced_patch_step or fast_refusal else 3
                    if (
                        reject_label == "text-only"
                        and text_n >= forced_tool_threshold
                        and not getattr(self, "_forced_tool_mode", False)
                    ):
                        from backend.services.agent_efficiency import forced_tool_num_predict

                        self._forced_tool_mode = True
                        self._step_num_predict = forced_tool_num_predict()
                        target_hint = self._resolve_text_reject_target_path(task_id)
                        try:
                            log_event("forced_tool_mode", f"after {text_n} text rejects")
                        except Exception:
                            pass
                        target_line = (
                            f"Target file: {target_hint}. read_file is allowed once, then apply_patch/write_file.\n"
                            if target_hint
                            else ""
                        )
                        messages.append(
                            {
                                "role": "system",
                                "content": (
                                    "=== FORCED TOOL MODE ===\n"
                                    + target_line
                                    + "Text-only replies exhausted. Next message MUST be a tool call "
                                    "(read_file, apply_patch, or write_file) — no prose."
                                ),
                            }
                        )
                    if text_reject_dup:
                        if fast_refusal and getattr(self, "_mid_step_backup_switched", False):
                            self._revert_dev_backup_model(
                                task_id,
                                reason="backup model repeated safety refusal",
                            )
                        if not fast_refusal and getattr(self, "_forced_tool_mode", False):
                            target = self._resolve_text_reject_target_path(task_id)
                            if target and not getattr(self, "_synthetic_read_fallback_used", False):
                                self._synthetic_read_fallback_used = True
                                if self._execute_synthetic_read_fallback(
                                    messages,
                                    task_id=task_id,
                                    target=target,
                                    tools_used=tools_used,
                                ):
                                    self._continue_after_synthetic_read(
                                        messages,
                                        target=target,
                                        plan_rejection_message=_PLAN_REJECTION_MESSAGE,
                                    )
                                    continue
                        if fast_refusal and getattr(self, "_mid_step_backup_switched", False):
                            if self._text_rejection_park_allowed(task_id):
                                parked = self._try_park_text_rejection_loop(
                                    task_id,
                                    text_n=text_n,
                                    content=content,
                                    tools_used=tools_used,
                                )
                                if parked:
                                    pending_lesson = ("text_rejection_loop", set(tools_used), parked)
                                    return parked
                        if self._text_rejection_park_allowed(task_id):
                            parked = self._try_park_text_rejection_loop(
                                task_id,
                                text_n=text_n,
                                content=content,
                                tools_used=tools_used,
                            )
                            if parked:
                                pending_lesson = ("text_rejection_loop", set(tools_used), parked)
                                return parked
                        stop_msg = (
                            "Stopped: text rejection loop — identical text repeated. "
                            "Use apply_patch or write_file."
                        )
                        add_system_log(self.role, "warning", stop_msg)
                        self._log_step_exit(stop_msg, "warning")
                        self._finish_run(status="failed", error=stop_msg)
                        pending_lesson = ("text_rejection_loop", set(tools_used), stop_msg)
                        return stop_msg
                    if (
                        reject_label == "text-only"
                        and getattr(self, "_forced_tool_mode", False)
                        and not getattr(self, "_synthetic_read_fallback_used", False)
                    ):
                        target = self._resolve_text_reject_target_path(task_id)
                        if target:
                            self._synthetic_read_fallback_used = True
                            if self._execute_synthetic_read_fallback(
                                messages,
                                task_id=task_id,
                                target=target,
                                tools_used=tools_used,
                            ):
                                self._continue_after_synthetic_read(
                                    messages,
                                    target=target,
                                    plan_rejection_message=_PLAN_REJECTION_MESSAGE,
                                )
                                continue
                        if fast_refusal and getattr(self, "_mid_step_backup_switched", False):
                            parked = self._try_park_text_rejection_loop(
                                task_id,
                                text_n=text_n,
                                content=content,
                                tools_used=tools_used,
                            )
                            if parked:
                                pending_lesson = ("text_rejection_loop", set(tools_used), parked)
                                return parked
                        parked = self._try_park_text_rejection_loop(
                            task_id,
                            text_n=text_n,
                            content=content,
                            tools_used=tools_used,
                        )
                        if parked:
                            pending_lesson = ("text_rejection_loop", set(tools_used), parked)
                            return parked
                    if decision_trace_enabled():
                        amend_llm_log_entry(
                            task_id,
                            iteration,
                            decision_trace=build_decision_trace(
                                outcome="text_rejected"
                                if reject_label == "text-only"
                                else "plan_rejected",
                                detail=(
                                    f"Rejected {reject_label} assistant text — "
                                    f"continuing to iter {next_iter}/{max_iterations}"
                                ),
                                rejection="text_only"
                                if reject_label == "text-only"
                                else "plan_only",
                            ),
                        )
                    reject_intent = build_live_intent(
                        phase="plan_reject" if reject_label == "plan-only" else "text_reject",
                        iteration=next_iter,
                        max_iterations=max_iterations,
                        reject_label=reject_label,
                    )
                    self._publish_work_progress(
                        task_id=task_id,
                        intent=reject_intent,
                        status=reject_intent,
                        iteration=iteration,
                        max_iterations=max_iterations,
                        run_status="thinking",
                        publish_activity_event=True,
                    )
                    messages.append({"role": "system", "content": _PLAN_REJECTION_MESSAGE})
                    # Micro-reflect: force a concrete next tool after repeated rejects (max 1/step).
                    reflect_injects = int(getattr(self, "_reflect_injects", 0) or 0)
                    if (plan_n + text_n) >= 2 and reflect_injects < 1:
                        self._reflect_injects = reflect_injects + 1
                        messages.append(
                            {
                                "role": "system",
                                "content": (
                                    "=== REFLECT ===\n"
                                    "Hypothesis: prior replies were plan/text-only. "
                                    "Next message MUST be a concrete tool call "
                                    "(apply_patch or write_file preferred). "
                                    "State one-line goal in the tool args path/content only — no plans."
                                ),
                            }
                        )
                    # Mid-step backup switch after repeated plan/text rejects.
                    if (
                        self.role == "Developer"
                        and (plan_n + text_n) >= 2
                        and not getattr(self, "_mid_step_backup_switched", False)
                    ):
                        try:
                            from backend.services.backup_model import (
                                arm_backup_for_agent,
                                backup_model,
                                primary_model,
                            )

                            tid = state.ACTIVE_SPRINT_TASK_ID
                            board_task = find_task_by_id(tid) if tid else None
                            if board_task:
                                backup = backup_model("dev")
                                primary = primary_model("dev")
                                if backup and backup != primary and backup != str(self.model or ""):
                                    armed = arm_backup_for_agent(
                                        "dev",
                                        board_task,
                                        reason=f"mid-step plan/text rejects ({plan_n}/{text_n})",
                                        force=True,
                                    )
                                    if armed or backup:
                                        try:
                                            from backend.services.ollama_warmup import (
                                                maybe_vram_unload_primary,
                                            )

                                            maybe_vram_unload_primary(primary, backup=backup)
                                        except Exception:
                                            pass
                                        self.model = backup
                                        self._mid_step_backup_switched = True
                                        add_system_log(
                                            self.role,
                                            "info",
                                            f"Mid-step backup switch → {backup} "
                                            f"(after {plan_n} plan / {text_n} text rejects)",
                                        )
                        except Exception:
                            pass
                    phase_stop = self._maybe_stop_after_dev_phase_nudge(tools_used)
                    if phase_stop:
                        pending_lesson = (
                            phase_stop[0],
                            set(tools_used),
                            phase_stop[1],
                        )
                        return phase_stop[1]
                    continue

                if task_id and content:
                    record_task_transcript(
                        task_id,
                        "assistant",
                        content,
                        agent=self.role,
                    )
                write_tools = tools_used & {"write_file", "apply_patch"}
                if (
                    self.role == "Product Owner"
                    and task_id
                    and get_task_lane(task_id) == "Needs PO"
                ):
                    from backend.services.po_clarification import PO_INCOMPLETE_STOP

                    add_system_log(self.role, "warning", PO_INCOMPLETE_STOP)
                    self._log_step_exit(PO_INCOMPLETE_STOP, "warning")
                    self._finish_run(status="failed", error=PO_INCOMPLETE_STOP)
                    pending_lesson = (
                        "po_clarification_incomplete",
                        set(tools_used),
                        PO_INCOMPLETE_STOP,
                    )
                    return PO_INCOMPLETE_STOP
                if tools_used and not write_tools:
                    tool_list = ", ".join(sorted(tools_used))
                    add_system_log(
                        self.role,
                        "warning",
                        f"Step ended after tools ({tool_list}) with no write_file or apply_patch",
                    )
                if write_tools and not self._step_had_successful_write():
                    exit_reason = "tool_failure_stop"
                elif write_tools:
                    exit_reason = "completed_with_writes"
                else:
                    exit_reason = "completed_text_only"
                add_system_log(
                    self.role,
                    "info",
                    f"Step exit: {exit_reason} tools=[{', '.join(sorted(tools_used)) or 'none'}]",
                )
                if write_tools and exit_reason != "completed_with_writes":
                    self._finish_run(status="failed", error="Write tools ran but no file changed.")
                    pending_lesson = (exit_reason, set(tools_used), content or "")
                    return content or "Patch did not apply."
                self._finish_run(status="completed")
                pending_lesson = (exit_reason, set(tools_used), content or "")
                return content or "Task completed."

            max_msg = "Max tool iterations reached without completing the task."
            write_tools = tools_used & {"write_file", "apply_patch"}
            if tools_used and not write_tools:
                tool_list = ", ".join(sorted(tools_used))
                add_system_log(
                    self.role,
                    "warning",
                    f"Step ended after tools ({tool_list}) with no write_file or apply_patch",
                )
            add_system_log(
                self.role,
                "warning",
                f"Step exit: max_iterations tools=[{', '.join(sorted(tools_used)) or 'none'}]",
            )
            log_event("max_iterations", max_msg)
            from backend.services.step_diagnostics import (
                build_step_progress,
                store_step_progress,
            )

            store_step_progress(
                build_step_progress(
                    task_id=task_id,
                    iterations_used=max_iterations,
                    iterations_max=max_iterations,
                    tools_used=tools_used,
                    failed_tool_keys=failed_tool_keys,
                    model_switches=int(getattr(self, "_model_switches", 0) or 0),
                )
            )
            self._log_step_exit(max_msg, "warning")
            self._finish_run(status="failed", error=max_msg)
            pending_lesson = ("max_iterations", set(tools_used), max_msg)
            return max_msg
        except Exception as exc:
            self._finish_run(status="failed", error=str(exc))
            pending_lesson = ("exception", set(tools_used), str(exc))
            raise
        finally:
            if pending_lesson:
                reason, tools, snip = pending_lesson
                self._save_step_lesson(reason, tools, snip)
            if task_id:
                task = find_task_by_id(task_id)
                if task:
                    try:
                        from backend.services.card_session import save_card_session_messages

                        save_card_session_messages(
                            task,
                            messages,
                            user_prompt_snapshot=user_prompt,
                            role=self.role,
                        )
                    except Exception:
                        pass
                    sync_task_files_from_transcript(task)
                    from backend.services.board_service import publish_board_update
                    from backend.services.project_service import save_current_project_state

                    try:
                        from backend.services.persistence_flush import flush_persistence

                        flush_persistence(force=True)
                    except Exception:
                        pass
                    save_current_project_state(immediate=True)
                    publish_board_update(task_id, source="task_files")

    def stream_messages(
        self,
        messages: List[Dict[str, str]],
    ) -> Generator[str, None, None]:
        """Streams Ollama chat response chunks; yields fallback token on failure."""
        full_messages: List[ChatMessage] = [
            {"role": "system", "content": self._build_system_content()},
            *messages,
        ]

        stream = self._chat(full_messages, stream=True)
        if stream is None:
            err_type = getattr(self, "_last_chat_error_type", None) or "other"
            err_detail = str(
                getattr(self, "_last_chat_error", None) or err_type or "chat returned no response"
            )
            yield self._outcome_for_failed_chat(err_type, err_detail)
            return

        try:
            for chunk in stream:
                content = chunk.message.content
                if content:
                    yield content
        except Exception as exc:
            yield self._outcome_for_failed_chat("error", str(exc))
