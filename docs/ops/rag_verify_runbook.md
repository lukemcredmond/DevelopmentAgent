# Verify RAG is active (memory + Qdrant)

Use this when sprint steps feel “blind” to the codebase or when step diagnostics show zero semantic context.

## 1. Workflow toggles

| Setting | Default | Purpose |
|---------|---------|---------|
| `enableSemanticSearch` | on | Qdrant index + hybrid search |
| `enableSemanticSprintContext` | on | Inject semantic chunks into sprint prompts |
| `enableHybridSearch` | on | RRF fuse dense + lexical hits |
| `semanticMinScore` | 0.35 | Drop weak dense hits before inject |
| `semanticSprintTopK` | 3 | Max chunks per step |
| `enableSemanticRerank` | off | Lexical overlap rerank after RRF (optional) |
| `memoryMinScore` | 0.35 | Drop weak agent-memory cosine hits |
| `enableStepLessonMemory` | on | Write failure lessons to SQLite memory |

## 2. Qdrant codebase index

1. Start Qdrant: `docker run -p 6333:6333 qdrant/qdrant`
2. Pull embed model: `ollama pull nomic-embed-text` (or your `embedModel`)
3. In the UI: **Workflow → Enable semantic search → Reindex codebase**
4. Confirm chunks &gt; 0 in index status or last context snapshot

API / state:

- After a sprint step builds prompt context, the backend sets `LAST_SPRINT_CONTEXT_SOURCES` with `qdrantIndexChunks`, `semanticUsed`, `semanticChunkCount`, `semanticPaths`.

## 3. Step diagnostics (support bundles)

Step JSON under `~/.allhands/diagnostics/<projectId>/` now includes:

| Field | Meaning |
|-------|---------|
| `retrievalContextSources` | Snapshot of sprint inject (same shape as UI context sources) |
| `semanticChunkCount` / `semanticUsed` | Top-level mirrors for quick grep |
| `semanticHits` | Path, score, source, optional `denseScore` / `rerankScore` |
| `memoryHitsUsed` | Agent memory RAG hits on first LLM turn (id, category, score, preview) |
| `retrievalFeedback` | Weak semantic hits near `semanticMinScore` (from task) |

If `semanticChunkCount` is **0** but Qdrant has chunks, check `enableSemanticSprintContext`, implementer preload caps, or empty task title/description.

If `memoryHitsUsed` is empty, corpus may be empty, scores below `memoryMinScore`, or prompts use `local_slm` profile with preload off.

## 4. Agent memory (SQLite)

- Database: `~/.allhands/scrum_memory.db` (see README)
- Retrieval: embed query at LLM time, top 3 hits (category boost when stuck)
- **Dev core block** is always injected separately from search

Cleanup noisy lessons: [`step_lesson_memory_cleanup.md`](step_lesson_memory_cleanup.md)

## 5. Quick checks

```bash
# Qdrant collections (adjust URL)
curl -s http://localhost:6333/collections | head

# Step trace semantic fields
jq '{semanticChunkCount, semanticHits, memoryHitsUsed, retrievalFeedback}' \
  ~/.allhands/diagnostics/<projectId>/step-TASK-*.json | head
```

## Related code

- Code RAG: [`backend/storage/code_index.py`](../../backend/storage/code_index.py)
- Memory RAG: [`backend/storage/memory_engine.py`](../../backend/storage/memory_engine.py)
- Sprint inject: [`backend/services/sprint_service.py`](../../backend/services/sprint_service.py)
- Diagnostics: [`backend/services/step_diagnostics.py`](../../backend/services/step_diagnostics.py)
