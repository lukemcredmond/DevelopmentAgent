# OpenRouter for AllHands

OpenRouter exposes an **OpenAI-compatible** API at `https://openrouter.ai/api/v1`. AllHands uses it via the same stack as LM Studio and **Cloud Dev** ([`llm_provider.py`](../../backend/services/llm_provider.py), [`cloud_dev_provider.py`](../../backend/services/cloud_dev_provider.py)).

## Quick setup

### Global chat (entire app)

1. Settings → **LLM PROVIDER** → **OpenRouter (cloud)**
2. Set **LLM API key** to your OpenRouter key (`sk-or-…`)
3. Pick a model id from [openrouter.ai/models](https://openrouter.ai/models) (workflow / project model fields)

Or Workflow → mirror `llmProviderPreset: openrouter` and `llmBaseUrl: https://openrouter.ai/api/v1`.

### Cloud Dev only (recommended)

Keep local **Ollama** for day-to-day Dev; use cloud when stuck:

1. Workflow → **Cloud Dev model** → enable
2. Click **Use OpenRouter preset** (fills base URL + suggests `openai/gpt-4o-mini`)
3. Paste OpenRouter API key in **API key**
4. Set **cloudDevUseFor** to `stuck_only` (default) or `implementer_autonomous`
5. Set **cloudDevStuckSteps** (e.g. 1–2) so arms after bad exits

## Required headers

OpenRouter expects attribution headers on API calls. AllHands sends automatically when the base URL contains `openrouter.ai`:

| Header | Workflow field | Default |
|--------|----------------|---------|
| `HTTP-Referer` | `openRouterHttpReferer` | `http://127.0.0.1:6767` |
| `X-Title` | `openRouterAppTitle` | `AllHands` |

Set these in workflow if you deploy behind a public URL (use your dashboard origin).

## Tool-capable models

Developer steps need **native or reliable tool calls** (`apply_patch`, `read_file`, …). Prefer models OpenRouter tags for tools/function calling. Run **Settings → Models → benchmark** against cloud Dev the same way as Ollama when testing a new `cloudDevModel`.

Cloud Dev does **not** fix empty Qdrant index, lint gates, or low native tool rate on local models — it is an escape hatch for hard cards.

## Hugging Face embeddings (optional)

When Ollama embed is unavailable, Workflow → **Embed preset → Hugging Face router**:

- URL: `https://router.huggingface.co/v1`
- Model example: `sentence-transformers/all-MiniLM-L6-v2`
- Token: use **LLM API key** field with a Hugging Face access token (`hf_…`)

Re-index Qdrant after changing embed model or dimension.

## Troubleshooting

| Symptom | Check |
|---------|--------|
| HTTP 401 | API key missing or wrong provider key |
| HTTP 402 / quota | OpenRouter credits / model access |
| No tools in Dev step | Model lacks tool support; try another catalog entry |
| Preflight fails on `/models` | Key + URL; network to openrouter.ai |

## Related

- Cloud stuck arming: [`cloud_dev_provider.py`](../../backend/services/cloud_dev_provider.py)
- RAG verify: [`rag_verify_runbook.md`](rag_verify_runbook.md)
