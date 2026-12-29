"""Preflight helpers for PO plan outline (model present, VRAM floor)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from backend.services.agent_efficiency import plan_outline_model


def model_present(model: str, available: List[str]) -> bool:
    if not model:
        return False
    if model in available:
        return True
    base = model.split(":")[0]
    return any(m.split(":")[0] == base for m in available)


def plan_outline_resource_constrained(ws: Dict[str, Any]) -> Tuple[bool, str]:
    """True when explore should be skipped (VRAM floor or outline model missing)."""
    name, _route = plan_outline_model(ws)
    if not name:
        return True, (
            "plan outline model not configured — set PO primary, planOutlineModel, "
            "or discordModelPresetFast in Workflow"
        )
    from backend.services.prompt_budget import describe_num_ctx_clamp

    fit = describe_num_ctx_clamp("po", settings=ws)
    if fit.get("atFloor"):
        return True, "num_ctx clamp at floor (VRAM)"
    try:
        from backend.services.llm_provider import get_chat_provider

        health = get_chat_provider().health()
        if not health.ok:
            return False, ""
        if not model_present(name, list(health.models or [])):
            return True, f"plan outline model '{name}' not on server — ollama pull {name}"
    except Exception:
        return False, ""
    return False, ""


def plan_outline_model_readiness(ws: Dict[str, Any]) -> Optional[str]:
    """Blocking message when no outline model can be resolved."""
    name, route = plan_outline_model(ws)
    if name:
        return None
    return (
        f"Plan outline preflight: no model configured ({route}). "
        "Set PO primary, planOutlineModel, or discordModelPresetFast — not the dev qwen preset default."
    )


def plan_outline_llm_readiness(ws: Dict[str, Any]) -> Optional[str]:
    """User-visible message when plan outline should not rely on explore; None if OK."""
    blocking = plan_outline_model_readiness(ws)
    if blocking:
        return blocking
    constrained, reason = plan_outline_resource_constrained(ws)
    if not constrained:
        return None
    return (
        f"Plan outline preflight: {reason}. "
        "See docs/ops/plan_outline_ollama_runbook.md — skipping explore, write-only path."
    )
