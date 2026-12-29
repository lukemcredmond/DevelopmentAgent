# Plan outline — Ollama troubleshooting

Use this when Product Owner logs show `LLM_CALL_FAILED`, `All Ollama attempts failed`, or VRAM `num_ctx` clamp during **Generating project plan outline**.

## 1. Verify Ollama and the model

```bash
curl -s http://localhost:11434/api/tags | head
ollama pull <your-plan-outline-model>   # see Workflow: planOutlineModel or PO primary
ollama run <your-plan-outline-model> "Reply OK only"
```

The backend health check only calls `/api/tags`. Chat can still fail if the model is missing, still loading, or out of VRAM.

**Which model runs plan outline?** Priority: **planOutlineModel** → **PO primary** → **discordModelPresetFast**. Plan outline does **not** use the hardcoded `qwen2.5-coder:7b` dev/discord preset unless you set one of those fields to it.

**Sprint Developer routing:** Non-coder model names (including `essentialai/rnj-1`) count as Dev tool-capable when your persisted **model benchmark** row meets **devBenchmarkMinToolsCapable** (default 70) and **devBenchmarkMinNativeCapable** (default 0.35). Without a qualifying benchmark row, Dev falls back to explore/fast presets (benchmark best → Dev primary → qwen 7b last resort). Run benchmarks from Settings → Models before relying on rnj or other general models for Dev.

## 2. VRAM and context

- If logs show `num_ctx … → … (VRAM)`, free GPU memory or disable **Workflow → ollamaNumCtxAuto** and set a fixed `numCtx` that fits.
- **planOutlineNumCtx** (default 8192) caps context for markdown write/refine only — lower than global `ollamaNumCtx` to reduce clamp noise and load time.
- Set **PO primary** or **planOutlineModel** to the model you want for markdown plans (not the dev coder preset).

## 3. Workflow

- Increase **ollamaRequestTimeoutSec** if the first load of a 7B model exceeds the default.
- Run **Preflight** in the UI before plan outline. Optional: enable **llmChatSmokeTest** for a one-message chat probe (uses the same plan outline model chain).
- **planOutlineModel**: optional override for write/refine only.
- **confirmSimulationFallback**: when chat fails during plan outline, the app may offer an offline plan stub via `SIMULATION_FALLBACK`.

## 4. Expected behavior

| Outcome | Meaning |
|---------|---------|
| `SIMULATION_FALLBACK` | Provider unreachable or plan-outline chat failure policy → offline stub / simulation gate |
| `LLM_CALL_FAILED: …` | Real error with detail (non-empty after B1 fix) |
| Empty outline, no stub | `LLM_CALL_FAILED` with simulation confirmation disabled |
