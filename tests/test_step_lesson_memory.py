"""Step lesson memory policy and markup guards."""

from __future__ import annotations

from backend.bootstrap import initialize
from backend.services.step_lesson_memory import (
    format_step_lesson_text,
    should_merge_step_lesson_into_core_block,
    should_persist_step_lesson,
)
from backend.services.tool_call_normalizer.utils import looks_like_raw_tool_markup
from backend.storage.memory_engine import SemanticMemoryEngine


def test_looks_like_raw_tool_markup_tool_request():
    xml = (
        "<tool_request>\n  <name>run_command</name>\n"
        "  <arguments>\n    <command>flutter pub get</command>\n"
        "  </arguments>\n</tool_request>"
    )
    assert looks_like_raw_tool_markup(xml) is True


def test_should_not_persist_success_by_default():
    assert should_persist_step_lesson("completed_with_writes") is False
    assert should_persist_step_lesson("completed_text_only") is False
    assert should_persist_step_lesson("max_iterations") is True


def test_should_persist_success_when_flag_on():
    ws = {"stepLessonMemoryOnSuccess": True}
    assert should_persist_step_lesson("completed_with_writes", ws) is True


def test_format_success_metadata_only_when_flag_on():
    ws = {"stepLessonMemoryOnSuccess": True}
    text = format_step_lesson_text(
        "completed_with_writes",
        {"apply_patch", "read_file"},
        "<tool_request>noise</tool_request>",
        files=["lib/main.dart"],
        ws=ws,
    )
    assert "tool_request" not in text
    assert "lib/main.dart" in text
    assert "apply_patch" in text


def test_core_block_merge_skips_success():
    assert (
        should_merge_step_lesson_into_core_block(
            "completed_with_writes",
            "Step stop=completed_with_writes; tools=[apply_patch].",
        )
        is False
    )
    assert (
        should_merge_step_lesson_into_core_block(
            "max_iterations",
            "Step stop=max_iterations; tools=[read_file]. Hit iteration cap.",
        )
        is True
    )


def test_save_step_lesson_success_does_not_touch_core_block(tmp_path):
    initialize()
    eng = SemanticMemoryEngine(db_path=str(tmp_path / "mem.db"))
    merge_calls: list = []
    original = eng.merge_lesson_into_core_block

    def _track(*a, **k):
        merge_calls.append(k)
        return original(*a, **k)

    eng.merge_lesson_into_core_block = _track  # type: ignore[method-assign]
    eng.save_step_lesson(
        "Developer",
        lesson="Step stop=completed_with_writes; tools=[apply_patch].",
        stop_reason="completed_with_writes",
        tools_used=["apply_patch"],
        task_id="T1",
        files=["a.dart"],
        project_id="proj",
    )
    assert merge_calls == []


def test_save_step_lesson_failure_merges_core_block(tmp_path):
    initialize()
    eng = SemanticMemoryEngine(db_path=str(tmp_path / "mem2.db"))
    merge_calls: list = []

    def _track(*a, **k):
        merge_calls.append(k)
        return {}

    eng.merge_lesson_into_core_block = _track  # type: ignore[method-assign]
    eng.save_step_lesson(
        "Developer",
        lesson="Step stop=max_iterations; tools=[read_file]. Stuck in read loop.",
        stop_reason="max_iterations",
        tools_used=["read_file"],
        task_id="T2",
        project_id="proj",
    )
    assert len(merge_calls) == 1


def test_save_step_lesson_skips_tool_request_snippet(monkeypatch):
    initialize()
    from backend import state
    from backend.agents.registry import agent_dev

    saved = []
    monkeypatch.setattr(
        agent_dev.memory,
        "save_step_lesson",
        lambda *args, **kwargs: saved.append(kwargs),
    )
    state.ACTIVE_SPRINT_TASK_ID = "TASK-1"
    try:
        agent_dev._save_step_lesson(
            "text_rejection_loop",
            {"read_file"},
            "<tool_request><name>run_command</name></tool_request>",
        )
    finally:
        state.ACTIVE_SPRINT_TASK_ID = None
    assert saved == []
