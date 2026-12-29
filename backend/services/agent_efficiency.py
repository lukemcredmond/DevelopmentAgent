"""Local-Ollama agent efficiency: lean prompts, phase model routing, per-turn tool caps."""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

# Ollama's Go parser rejects string keep_alive values without a unit
# ("-1" → `time: missing unit in duration "-1"`). Forever is `-1s`.
_KEEP_ALIVE_FOREVER = frozenset({"-1", "forever", "infinite", "inf", "indefinite"})

EFFICIENCY_STANDARD = "standard"
EFFICIENCY_HIGH = "high"


def get_efficiency_mode(ws: Optional[Dict[str, Any]] = None) -> str:
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    # Partial override dicts without the key should not force high (honor promptProfile).
    # Live settings always include the key via DEFAULT_WORKFLOW_SETTINGS merge.
    if "agentEfficiencyMode" not in ws:
        return EFFICIENCY_STANDARD
    raw = str(ws.get("agentEfficiencyMode") or EFFICIENCY_HIGH).strip().lower()
    if raw in (EFFICIENCY_STANDARD, "full", "normal"):
        return EFFICIENCY_STANDARD
    return EFFICIENCY_HIGH


def efficiency_high(ws: Optional[Dict[str, Any]] = None) -> bool:
    return get_efficiency_mode(ws) == EFFICIENCY_HIGH


def phase_model_routing_enabled(ws: Optional[Dict[str, Any]] = None) -> bool:
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    if single_model_mode_active(ws):
        if bool(ws.get("singleModelRespectPhaseRouting")):
            explore = str(ws.get("devExploreModel") or "").strip()
            patch = str(ws.get("devPatchModel") or "").strip()
            if explore and patch and explore != patch:
                return bool(ws.get("enablePhaseModelRouting", True))
        return False
    if "enablePhaseModelRouting" in ws:
        return bool(ws.get("enablePhaseModelRouting"))
    return efficiency_high(ws)


def single_model_mode_active(ws: Optional[Dict[str, Any]] = None) -> bool:
    """True when every role should share one model to avoid reload thrash.

    "auto" only engages when we actually know the inference host's VRAM and it is too
    small to hold two models. Unknown capacity leaves the operator's config alone.
    """
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    mode = str(ws.get("singleModelMode") or "auto").strip().lower()
    if mode in ("on", "true", "yes", "1"):
        return True
    if mode in ("off", "false", "no", "0"):
        return False
    try:
        from backend.services.llm_capacity import resolve_inference_capacity

        capacity = resolve_inference_capacity(ws)
    except Exception:
        return False
    return bool(capacity.known and capacity.vram_mb is not None and capacity.vram_mb < 16000)


def normalize_ollama_keep_alive(value: Any, *, default: str = "30m") -> str:
    """Return a keep_alive string Ollama's duration parser will accept.

    JSON numbers like -1 are valid, but this app always sends keep_alive as a
    string. Go's time.ParseDuration requires a unit, so "-1" and "300" fail.
    """
    raw = str(value if value is not None else "").strip()
    if not raw:
        return default
    lowered = raw.lower()
    if lowered in _KEEP_ALIVE_FOREVER:
        return "-1s"
    if raw[0] in "+-" and raw[1:].isdigit():
        return f"{raw}s"
    if raw.isdigit():
        return f"{raw}s"
    return raw


def effective_keep_alive(ws: Optional[Dict[str, Any]] = None) -> str:
    """How long the server should hold the model in VRAM after a turn.

    With one shared model there is nothing to evict, so holding it indefinitely removes
    reloads entirely. With several models on a card that only fits one, a long hold
    means the *next* role waits for an eviction, so we release promptly instead.
    """
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    configured = normalize_ollama_keep_alive(ws.get("ollamaKeepAlive"), default="30m")
    try:
        from backend.services.workflow_settings import get_execution_profile

        if get_execution_profile(ws) == "implementer":
            return configured
    except Exception:
        pass
    if single_model_mode_active(ws):
        return "-1s"
    try:
        from backend.services.llm_capacity import resolve_inference_capacity

        capacity = resolve_inference_capacity(ws)
    except Exception:
        return configured
    if capacity.known and capacity.vram_mb is not None and capacity.vram_mb < 16000:
        return "5m"
    return configured


def dev_num_predict_default(ws: Optional[Dict[str, Any]] = None) -> int:
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    return max(256, int(ws.get("devNumPredictDefault") or 2048))


def dev_eval_timeout_sec(ws: Optional[Dict[str, Any]] = None) -> float:
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    return max(15.0, float(ws.get("devEvalTimeoutSec") or 60))


def forced_tool_num_predict(ws: Optional[Dict[str, Any]] = None) -> int:
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    return max(512, int(ws.get("forcedToolNumPredict") or 256))


def dev_text_reject_num_predict(ws: Optional[Dict[str, Any]] = None) -> int:
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    return max(128, min(1024, int(ws.get("devTextRejectNumPredict") or 512)))


def truncation_pivot_num_predict(ws: Optional[Dict[str, Any]] = None) -> int:
    """Low cap when generation hit length without tool calls."""
    return min(dev_text_reject_num_predict(ws), forced_tool_num_predict(ws))


def single_model_name(ws: Optional[Dict[str, Any]] = None, *, fallback: str = "") -> str:
    """The one model every role uses in single-model mode (the Developer primary)."""
    from backend import state

    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    try:
        dev = str((getattr(state, "PRIMARY_MODELS", None) or {}).get("dev") or "").strip()
    except Exception:
        dev = ""
    primary = dev or str(fallback or "").strip()
    if not is_developer_tool_capable(primary):
        subst = _fast_coder_preset(ws)
        try:
            from backend.services.logs import add_system_log

            add_system_log(
                "System",
                "warning",
                f"single_model_substituted: {primary or '(empty)'} → {subst} (Developer requires a tool-capable coder)",
            )
            from backend.services.step_diagnostics import log_event

            log_event("single_model_substituted", f"{primary} -> {subst}")
        except Exception:
            pass
        return subst
    if _is_heavy_general_model(primary):
        return _fast_coder_preset(ws)
    return primary


def plan_outline_model_name(ws: Optional[Dict[str, Any]] = None) -> str:
    """Resolved model name for markdown-only plan outline (no hardcoded fallback)."""
    name, _reason = plan_outline_model(ws)
    return name


def plan_outline_model(
    ws: Optional[Dict[str, Any]] = None,
) -> Tuple[str, str]:
    """Return (model_name, route_reason) for PO plan outline markdown steps.

    Priority: planOutlineModel → PRIMARY_MODELS po → discordModelPresetFast.
    """
    from backend import state

    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    explicit = str(ws.get("planOutlineModel") or "").strip()
    if explicit:
        return explicit, "planOutlineModel"
    po = str((getattr(state, "PRIMARY_MODELS", None) or {}).get("po") or "").strip()
    if po:
        return po, "plan_outline_po_primary"
    fast = str(ws.get("discordModelPresetFast") or "").strip()
    if fast:
        return fast, "discordModelPresetFast"
    return "", "plan_outline_unconfigured"


_QWEN_FAST_CODER_LITERAL = "qwen2.5-coder:7b"


def _literal_fast_coder_fallback(ws: Optional[Dict[str, Any]] = None) -> str:
    """When workflow fast presets are empty: benchmark best → Dev primary → qwen literal."""
    from backend.services.model_benchmark_runner import get_benchmark_snapshot, pick_best_model

    snap = get_benchmark_snapshot()
    results = snap.get("results") if isinstance(snap.get("results"), list) else []
    best = str(snap.get("bestModel") or pick_best_model(results) or "").strip()
    if best and is_developer_tool_capable(best):
        return best
    try:
        from backend import state

        dev = str((getattr(state, "PRIMARY_MODELS", None) or {}).get("dev") or "").strip()
    except Exception:
        dev = ""
    if dev and is_developer_tool_capable(dev):
        return dev
    return _QWEN_FAST_CODER_LITERAL


def _fast_coder_preset(ws: Optional[Dict[str, Any]] = None) -> str:
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    explore = str(ws.get("devExploreModel") or "").strip()
    fast = str(ws.get("discordModelPresetFast") or "").strip() or _literal_fast_coder_fallback(ws)
    if explore and _is_coder_model(explore) and not _is_heavy_general_model(explore):
        return explore
    return fast


def _heavy_primary_fast_model(
    *,
    role: str,
    primary: str,
    ws: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """When the configured primary is a slow general model, prefer a small coder."""
    if not _is_heavy_general_model(primary):
        return None
    from backend.services.prompt_budget import normalize_role_key

    fast = _fast_coder_preset(ws)
    role_key = normalize_role_key(role) or ""
    if role_key in ("po", "dev", "cr", "qa"):
        return fast
    return None


def effective_role_model(
    *,
    role: str,
    primary_model: str,
    phase: Optional[str] = None,
    backup_model: Optional[str] = None,
    ws: Optional[Dict[str, Any]] = None,
    defer_patch_routing: bool = False,
) -> Tuple[str, str]:
    """Resolve the model name used for this agent step/turn."""
    return resolve_step_model(
        role=role,
        phase=phase,
        primary_model=primary_model,
        backup_model=backup_model,
        ws=ws,
        defer_patch_routing=defer_patch_routing,
    )


def resolve_step_model(
    *,
    role: str,
    phase: Optional[str],
    primary_model: str,
    backup_model: Optional[str] = None,
    ws: Optional[Dict[str, Any]] = None,
    defer_patch_routing: bool = False,
) -> Tuple[str, str]:
    """
    Return (model_name, reason) for this LLM turn.
    Thin hook for future cloud providers — same signature.

    Explore prefers a fast tool-friendly coder; Patch/Verify prefer a reliable
    tool-calling coder (avoid general chat models like Gemma for patch).
    """
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    primary = (primary_model or "").strip() or "qwen2.5-coder:14b"

    if role == "Developer" and not str(phase or "").strip():
        phase = "explore"

    if single_model_mode_active(ws) and not (
        role == "Developer"
        and phase_model_routing_enabled(ws)
        and str(phase or "").strip()
    ):
        # One model for every role and phase: a lane change must never cost a reload.
        chosen = single_model_name(ws, fallback=primary)
        if chosen != primary:
            return chosen, "single_model"
        fast = _heavy_primary_fast_model(role=role, primary=primary, ws=ws)
        if fast:
            return fast, "single_model_heavy_primary_fast"
        return chosen, "single_model"

    if role != "Developer" or not phase_model_routing_enabled(ws) or not str(phase or "").strip():
        if role == "Developer" and not is_developer_tool_capable(primary):
            subst = developer_tool_capable_or_preset(primary, ws)
            return subst, "dev_primary_not_tool_capable"
        fast = _heavy_primary_fast_model(role=role, primary=primary, ws=ws)
        if fast:
            from backend.services.prompt_budget import normalize_role_key

            rk = normalize_role_key(role) or "role"
            return fast, f"{rk}_heavy_primary_fast"
        return primary, "role_primary"

    fast = str(ws.get("discordModelPresetFast") or "").strip() or _literal_fast_coder_fallback(ws)
    quality = str(ws.get("discordModelPresetQuality") or "").strip() or "qwen2.5-coder:14b"

    explore = str(ws.get("devExploreModel") or "").strip()
    if not explore:
        # Prefer explicit fast preset over backup (backup may be another heavy model).
        explore = fast
        if backup_model and _is_coder_model(str(backup_model)):
            # Only use backup for explore when it looks like a small/mid coder.
            explore = str(backup_model).strip() or explore
    if not explore:
        explore = _literal_fast_coder_fallback(ws)
    explore = developer_tool_capable_or_preset(explore, ws)
    # Never burn a heavy general-chat primary on Explore when a fast coder exists.
    if _is_heavy_general_model(explore) and fast:
        explore = fast

    patch = str(ws.get("devPatchModel") or "").strip()
    if not patch:
        if _is_heavy_general_model(primary) or not _is_coder_model(primary):
            patch = quality if _is_coder_model(quality) else "qwen2.5-coder:14b"
        else:
            patch = primary
    if not patch:
        patch = primary

    ph = str(phase or "explore").strip().lower()
    if ph in ("explore", ""):
        return explore, "phase_explore"
    if defer_patch_routing:
        return primary, "phase_patch_deferred_recovery"
    # patch / verify / done / stuck → stronger coder (keep warm for verify)
    return patch, f"phase_{ph or 'patch'}"


def _is_coder_model(model: str) -> bool:
    m = (model or "").strip().lower()
    if not m:
        return False
    return any(
        tok in m
        for tok in (
            "coder",
            "codestral",
            "deepseek-coder",
            "starcoder",
            "qwen2.5-coder",
            "qwen3-coder",
        )
    )


def is_developer_tool_capable(model: str) -> bool:
    """Coder name heuristics, else persisted benchmark Tools + native rate."""
    name = (model or "").strip()
    if not name:
        return False
    if _is_coder_model(name):
        return True
    from backend.services.dev_model_benchmark_guard import is_benchmark_dev_tool_capable

    return is_benchmark_dev_tool_capable(name)


def developer_tool_capable_or_preset(model: str, ws: Optional[Dict[str, Any]] = None) -> str:
    if is_developer_tool_capable(model):
        return model
    return _fast_coder_preset(ws)


def _is_heavy_general_model(model: str) -> bool:
    """True for large general/chat models that are slow and weak at native tool calls."""
    m = (model or "").strip().lower()
    if not m or _is_coder_model(m):
        return False
    if "mimo" in m and "instruct" not in m:
        return True
    return any(
        tok in m
        for tok in (
            "gemma",
            "llama3",
            "llama-3",
            "mistral",
            "phi4",
            "phi-4",
            "command-r",
            "qwen3",
        )
    )


def max_tools_per_llm_turn(*, phase: Optional[str] = None, ws: Optional[Dict[str, Any]] = None) -> int:
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    ph = str(phase or "explore").strip().lower()
    if efficiency_high(ws):
        base = max(1, int(ws.get("maxToolsPerLlmTurn") or 3))
        if ph in ("patch", "verify", "done"):
            return min(2, base)
        return base
    if ws.get("maxToolsPerLlmTurn") not in (None, ""):
        return max(1, int(ws.get("maxToolsPerLlmTurn") or 3))
    return 12


def apply_tool_turn_cap(
    calls: list,
    *,
    phase: Optional[str] = None,
    ws: Optional[Dict[str, Any]] = None,
) -> Tuple[list, list, int]:
    """
    Soft-cap tool calls in one assistant message.
    Returns (to_execute, deferred, cap).
    """
    cap = max_tools_per_llm_turn(phase=phase, ws=ws)
    if len(calls) <= cap:
        return list(calls), [], cap
    return list(calls[:cap]), list(calls[cap:]), cap


def effective_max_llm_iterations(ws: Optional[Dict[str, Any]] = None) -> int:
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    return max(1, int(ws.get("maxLlmIterationsPerStep") or 8))


def effective_max_tool_failures(ws: Optional[Dict[str, Any]] = None) -> int:
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    return max(1, int(ws.get("maxToolFailuresPerStep") or 5))


def should_throttle_step_recap(
    *,
    tool_batch_index: int,
    phase_graph_active: bool,
    ws: Optional[Dict[str, Any]] = None,
) -> bool:
    """
    Return True if this batch should SKIP appending a step recap.
    High mode: at most every 2nd batch; skip entirely when phase graph is on.
    """
    if ws is None:
        from backend.services.workflow_settings import get_workflow_settings

        ws = get_workflow_settings()
    if not efficiency_high(ws):
        return False
    if phase_graph_active and bool(ws.get("enableDevPhaseGraph", True)):
        return True
    # 1-based batch index: allow 2, 4, 6...
    return int(tool_batch_index or 0) % 2 != 0
