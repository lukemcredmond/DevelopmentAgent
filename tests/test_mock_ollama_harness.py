"""Fast harness regression tests (no live LLM)."""

from backend.services.mock_ollama_harness import SCENARIOS, run_all_scenarios, run_scenario
from backend.services.tool_turn_messages import validate_tool_turn_pairing


def test_harness_scenarios_all_pass_except_negative_fixture():
    results = run_all_scenarios()
    by_id = {r["id"]: r for r in results}
    assert len(by_id) == len(SCENARIOS)
    for scenario in SCENARIOS:
        result = by_id[scenario.id]
        if scenario.id == "broken_interleaved_nudge":
            assert result["ok"] is True
            continue
        assert result["ok"], result["errors"]


def test_multi_tool_turn_roundtrip_pairing():
    scenario = next(s for s in SCENARIOS if s.id == "multi_tool_turn_roundtrip")
    assert validate_tool_turn_pairing(scenario.messages) is None
    outcome = run_scenario(scenario)
    assert outcome["ok"]


def test_assign_stable_tool_call_ids_on_fake_calls():
    from backend.services.tool_turn_messages import assign_stable_tool_call_ids

    class Fn:
        name = "read_file"
        arguments = {}

    class Call:
        function = Fn()

    calls = [Call(), Call()]
    ids = assign_stable_tool_call_ids(calls)
    assert ids == ["call_0", "call_1"]


def test_openai_compat_strips_kimi_is_error_from_messages():
    from backend.services.llm_provider import apply_openai_compat_request_rules

    payload = {
        "model": "kimi-k2.5",
        "messages": [
            {"role": "tool", "content": "x", "is_error": True},
        ],
    }
    out = apply_openai_compat_request_rules("kimi-k2.5", payload)
    assert "is_error" not in out["messages"][0]


def test_reasoning_model_strips_temperature():
    from backend.services.llm_provider import apply_openai_compat_request_rules

    payload = {"model": "o3-mini", "temperature": 0.2, "top_p": 0.9}
    out = apply_openai_compat_request_rules("o3-mini", payload)
    assert "temperature" not in out
    assert "top_p" not in out


def test_streaming_delta_reassembly():
    from backend.services.mock_ollama_harness import reassemble_streaming_deltas

    deltas = [
        {"delta": {"content": "He"}},
        {"delta": {"content": "llo"}},
        {
            "delta": {
                "tool_calls": [
                    {"index": 0, "id": "tc1", "function": {"name": "read_", "arguments": '{"path"'}},
                ]
            }
        },
        {
            "delta": {
                "tool_calls": [
                    {"index": 0, "function": {"arguments": ':"a.py"}'}},
                ]
            }
        },
    ]
    msg = reassemble_streaming_deltas(deltas)
    assert msg["content"] == "Hello"
    assert msg["tool_calls"][0]["function"]["name"] == "read_"
    assert '"path"' in msg["tool_calls"][0]["function"]["arguments"]


def test_truncated_read_footer_scenario_passes():
    from backend.services.mock_ollama_harness import SCENARIOS, run_scenario

    scenario = next(s for s in SCENARIOS if s.id == "truncated_read_footer_shape")
    assert run_scenario(scenario)["ok"]


def test_gpt5_max_completion_tokens_rename():
    from backend.services.llm_provider import apply_openai_compat_request_rules

    payload = {"model": "gpt-5-mini", "max_tokens": 1024}
    out = apply_openai_compat_request_rules("gpt-5-mini", payload)
    assert out.get("max_completion_tokens") == 1024
    assert "max_tokens" not in out