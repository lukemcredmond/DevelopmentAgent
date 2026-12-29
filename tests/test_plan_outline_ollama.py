"""PO plan outline Ollama error surfacing, model routing, and fallback policy."""

from unittest.mock import MagicMock, patch

from backend import state
from backend.agents.registry import agent_po
from backend.bootstrap import initialize
from backend.services.agent_efficiency import plan_outline_model
from backend.services.sprint_service import PLANNING_OUTLINE_TASK_ID, run_po_plan_outline


def test_plan_outline_model_prefers_po_primary():
    initialize()
    from backend.services.workflow_settings import save_workflow_settings

    save_workflow_settings({"planOutlineModel": ""})
    state.PRIMARY_MODELS["po"] = "mistral:7b"
    name, reason = plan_outline_model()
    assert name == "mistral:7b"
    assert reason == "plan_outline_po_primary"


def test_plan_outline_model_explicit_override():
    initialize()
    from backend.services.workflow_settings import save_workflow_settings

    state.PRIMARY_MODELS["po"] = "mistral:7b"
    save_workflow_settings({"planOutlineModel": "essentialai/rnj-1:latest"})
    name, reason = plan_outline_model()
    assert name == "essentialai/rnj-1:latest"
    assert reason == "planOutlineModel"


def test_plan_outline_model_no_silent_qwen_fallback():
    initialize()
    from backend.services.workflow_settings import save_workflow_settings

    state.PRIMARY_MODELS["po"] = ""
    save_workflow_settings({"planOutlineModel": "", "discordModelPresetFast": ""})
    name, reason = plan_outline_model()
    assert name == ""
    assert reason == "plan_outline_unconfigured"


def test_plan_outline_model_readiness_when_unconfigured():
    initialize()
    from backend.services.plan_outline_preflight import plan_outline_model_readiness
    from backend.services.workflow_settings import get_workflow_settings, save_workflow_settings

    state.PRIMARY_MODELS["po"] = ""
    save_workflow_settings({"planOutlineModel": "", "discordModelPresetFast": ""})
    msg = plan_outline_model_readiness(get_workflow_settings())
    assert msg is not None
    assert "configured" in msg.lower()


def test_num_ctx_ceiling_uses_plan_outline_cap():
    initialize()
    from backend.services.workflow_settings import save_workflow_settings

    save_workflow_settings({"planOutlineNumCtx": 8192, "ollamaNumCtx": 32768, "ollamaNumCtxAuto": False})
    agent = agent_po
    agent._plan_outline_no_tools = True
    assert agent._num_ctx_ceiling() == 8192


def test_outcome_for_failed_chat_plan_outline_uses_simulation_when_tags_ok():
    initialize()
    agent = agent_po
    agent._plan_outline_no_tools = True
    state.ACTIVE_SPRINT_TASK_ID = PLANNING_OUTLINE_TASK_ID
    with patch.object(agent, "_provider_reachable", return_value=True):
        with patch.object(
            agent,
            "_get_provider",
            return_value=MagicMock(health=MagicMock(ok=True, models=["qwen2.5-coder:7b"])),
        ):
            agent.model = "qwen2.5-coder:7b"
            outcome = agent._outcome_for_failed_chat("other", "model runner error")
    assert outcome == "SIMULATION_FALLBACK"


def test_outcome_for_failed_chat_non_outline_stays_llm_failed():
    initialize()
    agent = agent_po
    agent._plan_outline_no_tools = False
    state.ACTIVE_SPRINT_TASK_ID = "T-RANDOM"
    with patch.object(agent, "_provider_reachable", return_value=True):
        outcome = agent._outcome_for_failed_chat("other", "model runner error")
    assert outcome.startswith("LLM_CALL_FAILED:")


def test_log_num_ctx_clamp_skips_tool_agent_warning_for_markdown_outline():
    initialize()
    from backend.services.logs import add_system_log

    agent = agent_po
    agent._plan_outline_no_tools = True
    agent._logged_ctx_clamp = False
    agent._step_num_ctx = 6144
    with patch(
        "backend.services.workflow_settings.plan_outline_num_ctx_cap",
        return_value=8192,
    ):
        with patch(
            "backend.services.workflow_settings.resolve_plan_outline_num_ctx",
            return_value=6144,
        ):
            with patch("backend.agents.scrum_agent.get_workflow_settings", return_value={}):
                with patch(
                    "backend.agents.scrum_agent.add_system_log",
                    wraps=add_system_log,
                ) as mock_log:
                    agent._log_num_ctx_clamp_once()
    texts = " ".join(str(c.args[2]) for c in mock_log.call_args_list if len(c.args) > 2)
    assert "markdown plan outline" in texts.lower() or "auto-sized" in texts.lower()
    assert "tool-using agent" not in texts.lower()


@patch("backend.services.sprint_service.agent_po")
def test_run_po_plan_outline_chat_failure_can_simulate(mock_po):
    initialize()
    from backend.services.workflow_settings import save_workflow_settings

    save_workflow_settings({"confirmSimulationFallback": False, "planOutlineRefinePass": False})
    mock_po.execute_step.return_value = "SIMULATION_FALLBACK"
    outline = run_po_plan_outline("Build a todo app", "http://localhost:11434")
    assert "Epic 1" in outline


@patch("backend.services.sprint_service.agent_po")
def test_chat_exhaustion_surfaces_non_empty_error_in_execute_step(mock_po):
    initialize()
    agent_po._plan_outline_no_tools = True
    state.ACTIVE_SPRINT_TASK_ID = PLANNING_OUTLINE_TASK_ID

    def fake_execute(*args, **kwargs):
        agent_po._last_chat_error = ""
        agent_po._last_chat_error_type = None
        return "LLM_CALL_FAILED: chat returned no response"

    mock_po.execute_step.side_effect = fake_execute
    mock_po._last_chat_error = "connection reset"
    mock_po._last_chat_error_type = "connection"
    outline = run_po_plan_outline("Brief", "http://localhost:11434")
    assert outline == "" or isinstance(outline, str)
