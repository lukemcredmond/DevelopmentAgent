"""Tool-turn message contract helpers (claw-style pairing and stable tool_call ids)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple


def assign_stable_tool_call_ids(calls: Sequence[Any], *, prefix: str = "call") -> List[str]:
    """Ensure every tool call has a stable id; returns ids in order."""
    ids: List[str] = []
    for index, call in enumerate(calls):
        existing = getattr(call, "id", None)
        if existing:
            ids.append(str(existing))
            continue
        new_id = f"{prefix}_{index}"
        ids.append(new_id)
        if isinstance(call, dict):
            call["id"] = new_id
            continue
        model_copy = getattr(call, "model_copy", None)
        if callable(model_copy):
            try:
                object.__setattr__(call, "id", new_id)  # type: ignore[attr-defined]
            except Exception:
                pass
        else:
            try:
                setattr(call, "id", new_id)
            except Exception:
                pass
    return ids


def serialize_assistant_tool_calls(tool_calls: Sequence[Any]) -> List[Dict[str, Any]]:
    """Serialize tool calls with ids for chat history."""
    out: List[Dict[str, Any]] = []
    for index, tc in enumerate(tool_calls or []):
        if isinstance(tc, dict):
            fn = tc.get("function") or {}
            name = fn.get("name")
            args = fn.get("arguments")
            call_id = tc.get("id") or f"call_{index}"
        else:
            fn = getattr(tc, "function", None)
            name = getattr(fn, "name", None) if fn else None
            args = getattr(fn, "arguments", None) if fn else None
            call_id = getattr(tc, "id", None) or f"call_{index}"
        if not name:
            continue
        out.append(
            {
                "id": str(call_id),
                "type": "function",
                "function": {"name": str(name), "arguments": args or {}},
            }
        )
    return out


def contiguous_tool_messages_after_assistant(
    messages: Sequence[Dict[str, Any]],
) -> List[Tuple[int, int, List[str]]]:
    """For each assistant message with tool_calls, return (index, count, expected_ids)."""
    specs: List[Tuple[int, int, List[str]]] = []
    for index, msg in enumerate(messages):
        if str(msg.get("role") or "") != "assistant":
            continue
        tcs = msg.get("tool_calls") or []
        if not tcs:
            continue
        ids: List[str] = []
        for i, tc in enumerate(tcs):
            if isinstance(tc, dict):
                ids.append(str(tc.get("id") or f"call_{i}"))
            else:
                ids.append(str(getattr(tc, "id", None) or f"call_{i}"))
        specs.append((index, len(ids), ids))
    return specs


def validate_tool_turn_pairing(messages: Sequence[Dict[str, Any]]) -> Optional[str]:
    """Return an error string if tool results are not contiguous after assistant tool_calls."""
    for assist_index, count, expected_ids in contiguous_tool_messages_after_assistant(messages):
        if count <= 0:
            continue
        seen: List[str] = []
        cursor = assist_index + 1
        while cursor < len(messages) and len(seen) < count:
            role = str(messages[cursor].get("role") or "")
            if role == "tool":
                tid = str(messages[cursor].get("tool_call_id") or messages[cursor].get("name") or "")
                seen.append(tid)
                cursor += 1
                continue
            if role in ("system", "user"):
                return (
                    f"messages.{cursor}: {role} interrupts tool results for assistant "
                    f"tool_calls at messages.{assist_index} (expected {count} contiguous tool messages)"
                )
            break
        if len(seen) != count:
            return (
                f"assistant at messages.{assist_index} issued {count} tool call(s) "
                f"but only {len(seen)} contiguous tool message(s) followed"
            )
        for got, want in zip(seen, expected_ids):
            if got and want and got != want:
                return f"tool_call_id mismatch: expected {want}, got {got}"
    return None


def count_roles_between(
    messages: Sequence[Dict[str, Any]],
    start: int,
    end: int,
    role: str,
) -> int:
    return sum(1 for i in range(start, end) if str(messages[i].get("role") or "") == role)