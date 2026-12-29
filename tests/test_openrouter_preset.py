"""OpenRouter preset and Hugging Face embed preset."""

from backend.services.llm_provider import (
    DEFAULT_OPENROUTER_URL,
    EMBED_PRESET_HUGGINGFACE,
    PRESET_OPENROUTER,
    OpenAICompatProvider,
    apply_embed_preset,
    apply_llm_preset,
    chat_config,
    embed_config,
    normalize_llm_provider_settings,
)


def test_apply_llm_preset_openrouter():
    out = apply_llm_preset(PRESET_OPENROUTER)
    assert out["llmProvider"] == "openai_compat"
    assert out["llmBaseUrl"] == DEFAULT_OPENROUTER_URL


def test_chat_config_openrouter_preset():
    ws = {
        "llmProviderPreset": PRESET_OPENROUTER,
        "llmBaseUrl": "",
        "llmApiKey": "sk-or-test",
    }
    cfg = chat_config(ws=ws)
    assert cfg["baseUrl"] == DEFAULT_OPENROUTER_URL
    assert cfg["provider"] == "openai_compat"


def test_normalize_openrouter_preset_sets_url():
    data = normalize_llm_provider_settings(
        {"llmProviderPreset": PRESET_OPENROUTER, "llmBaseUrl": "http://localhost:11434"}
    )
    assert data["llmBaseUrl"] == DEFAULT_OPENROUTER_URL


def test_openrouter_headers():
    prov = OpenAICompatProvider(DEFAULT_OPENROUTER_URL, api_key="sk-or-test")
    headers = prov._headers()
    assert headers["Authorization"].startswith("Bearer ")
    assert "HTTP-Referer" in headers
    assert headers.get("X-Title")


def test_embed_preset_huggingface():
    ws = {
        "embedProviderPreset": EMBED_PRESET_HUGGINGFACE,
        "llmApiKey": "hf_test",
    }
    cfg = embed_config(ws=ws)
    assert cfg["provider"] == "openai_compat"
    assert "huggingface.co" in cfg["baseUrl"]
    assert cfg["apiKey"] == "hf_test"


def test_apply_embed_preset_fields():
    hf = apply_embed_preset(EMBED_PRESET_HUGGINGFACE)
    assert hf["embedProvider"] == "openai_compat"
    assert "huggingface" in hf["embedBaseUrl"]
