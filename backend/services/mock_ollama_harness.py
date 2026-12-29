"""Deterministic harness scenarios — message-shape regression without a live LLM."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

from backend.services.llm_provider import sanitize_ollama_chat_messages, to_openai_messages
from backend.services.tool_turn_messages import validate_tool_turn_pairing


@dataclass(frozen=True)
class HarnessScenario:
    id: str
    description: str
    messages: List[Dict[str, Any]]


SCENARIOS: List[HarnessScenario] = [
    HarnessScenario(
        id="multi_tool_turn_roundtrip",
        description="Two tool results must follow one assistant turn without interleaved system nudges",
        messages=[
            {"role": "user", "content": "read a and b"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "call_0", "function": {"name": "read_file", "arguments": {"path": "a.txt"}}},
                    {"id": "call_1", "function": {"name": "read_file", "arguments": {"path": "b.txt"}}},
                ],
            },
            {"role": "tool", "tool_call_id": "call_0", "content": "alpha"},
            {"role": "tool", "tool_call_id": "call_1", "content": "beta"},
        ],
    ),
    HarnessScenario(
        id="system_nudge_after_tools",
        description="System guidance may appear only after all tool messages for the turn",
        messages=[
            {"role": "user", "content": "grep"},
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "call_0", "function": {"name": "grep", "arguments": {"pattern": "x"}}},
                ],
            },
            {"role": "tool", "tool_call_id": "call_0", "content": "matches"},
            {"role": "system", "content": "=== OBSERVATION ===\nUse results above."},
        ],
    ),
    HarnessScenario(
        id="ollama_mid_system_becomes_user",
        description="sanitize_ollama_chat_messages lifts mid-thread system to user",
        messages=[
            {"role": "system", "content": "root system"},
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": "ok"},
            {"role": "system", "content": "=== REJECT ===\nmust call tool"},
        ],
    ),
    HarnessScenario(
        id="openai_tool_chain",
        description="OpenAI conversion preserves tool_call_id on tool role",
        messages=[
            {"role": "user", "content": "patch"},
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "tc1",
                        "type": "function",
                        "function": {"name": "apply_patch", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "tc1", "content": "ok"},
        ],
    ),
    HarnessScenario(
        id="broken_interleaved_nudge",
        description="Negative fixture — system between tool results",
        messages=[
            {"role": "user", "content": "x"},
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "call_0", "function": {"name": "read_file", "arguments": {}}},
                    {"id": "call_1", "function": {"name": "read_file", "arguments": {}}},
                ],
            },
            {"role": "tool", "tool_call_id": "call_0", "content": "a"},
            {"role": "system", "content": "do not interrupt"},
            {"role": "tool", "tool_call_id": "call_1", "content": "b"},
        ],
    ),
    HarnessScenario(
        id="empty_tool_calls_assistant",
        description="Assistant turn with empty tool_calls array should still pair with no tools",
        messages=[
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "thinking...", "tool_calls": []},
        ],
    ),
    HarnessScenario(
        id="truncated_read_footer_shape",
        description="read_file output includes re-read footer after truncation",
        messages=[
            {"role": "user", "content": "read"},
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "call_0", "function": {"name": "read_file", "arguments": {"path": "big.txt"}}},
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_0",
                "content": "line1\nline2\n[read_file footer] path=big.txt totalLines=2 truncated=true re-read: read_file path='big.txt' offset=3 limit=200]",
            },
        ],
    ),
]


def reassemble_streaming_deltas(deltas: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Collapse OpenAI-style streaming deltas into one assistant message (test helper)."""
    content_parts: List[str] = []
    tool_calls_acc: Dict[int, Dict[str, Any]] = {}
    for delta in deltas:
        msg = delta.get("delta") or delta.get("message") or delta
        if not isinstance(msg, dict):
            continue
        piece = msg.get("content")
        if piece:
            content_parts.append(str(piece))
        for tc in msg.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            idx = int(tc.get("index") or 0)
            acc = tool_calls_acc.setdefault(
                idx,
                {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
            )
            if tc.get("id"):
                acc["id"] = str(tc["id"])
            fn = tc.get("function") or {}
            if isinstance(fn, dict):
                if fn.get("name"):
                    acc["function"]["name"] = str(fn["name"])
                if fn.get("arguments"):
                    acc["function"]["arguments"] += str(fn["arguments"])
    tool_calls = [tool_calls_acc[i] for i in sorted(tool_calls_acc)]
    return {
        "role": "assistant",
        "content": "".join(content_parts),
        "tool_calls": tool_calls or None,
    }


def run_scenario(scenario: HarnessScenario) -> Dict[str, Any]:
    """Run checks for one scenario; returns {ok, errors, openai_count, ollama_count}."""
    errors: List[str] = []
    pairing = validate_tool_turn_pairing(scenario.messages)
    if scenario.id == "broken_interleaved_nudge":
        if pairing is None:
            errors.append("expected pairing validation to fail")
    elif pairing:
        errors.append(pairing)

    ollama = sanitize_ollama_chat_messages(scenario.messages)
    if scenario.id == "ollama_mid_system_becomes_user":
        roles = [m.get("role") for m in ollama]
        if roles.count("system") != 1:
            errors.append(f"expected single system message, got roles={roles}")
        if not any(str(m.get("content") or "").startswith("=== REJECT") for m in ollama if m.get("role") == "user"):
            errors.append("mid-thread system nudge should become user role")

    openai = to_openai_messages(scenario.messages)
    tool_msgs = [m for m in openai if m.get("role") == "tool"]
    if scenario.id in ("multi_tool_turn_roundtrip", "openai_tool_chain") and not tool_msgs:
        errors.append("expected tool messages in openai conversion")
    if scenario.id == "empty_tool_calls_assistant":
        assistant = [m for m in scenario.messages if m.get("role") == "assistant"]
        if not assistant or assistant[0].get("tool_calls") != []:
            errors.append("fixture must have empty tool_calls list")
    if scenario.id == "truncated_read_footer_shape":
        tool = next(m for m in scenario.messages if m.get("role") == "tool")
        if "read_file footer" not in str(tool.get("content") or ""):
            errors.append("expected read_file footer in tool content")

    return {
        "id": scenario.id,
        "ok": not errors,
        "errors": errors,
        "openaiMessageCount": len(openai),
        "ollamaMessageCount": len(ollama),
    }


def run_all_scenarios(scenarios: Optional[Sequence[HarnessScenario]] = None) -> List[Dict[str, Any]]:
    items = list(scenarios or SCENARIOS)
    return [run_scenario(s) for s in items]


def scenario_ids() -> List[str]:
    return [s.id for s in SCENARIOS]