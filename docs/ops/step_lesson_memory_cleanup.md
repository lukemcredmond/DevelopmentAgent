# Step lesson memory — cleanup and settings

End-of-step lessons (`kind: step_lesson` in `scrum_memory.db`) are written when **enableStepLessonMemory** is on. As of the step-lesson policy update:

- **Success exits** (`completed_with_writes`, `completed_text_only`, `task_done`, …) are **not saved** unless **stepLessonMemoryOnSuccess** is enabled (default **off**).
- Raw assistant snippets containing **tool markup** (`<tool_request>`, `<tool_call>`, …) are **not saved**.
- **Dev core memory** bullets are merged only for **failure/stuck** stop reasons (e.g. `max_iterations`, `text_rejection_loop`), not routine success.

## Workflow toggles

| Setting | Default | Effect |
|---------|---------|--------|
| `enableStepLessonMemory` | on | Master switch for step lessons |
| `stepLessonMemoryOnSuccess` | off | When on, success steps save metadata-only lessons (tools, files) without chat snippets |

## One-time cleanup of noisy rows

Inspect candidates (JSON `lesson` field or embedded markup):

```bash
sqlite3 scrum_memory.db "SELECT id, category, substr(content,1,120) FROM memories WHERE content LIKE '%step_lesson%' AND content LIKE '%completed_with_writes%' LIMIT 20;"
```

Delete success telemetry lessons (adjust path to your DB):

```bash
sqlite3 scrum_memory.db "DELETE FROM memories WHERE content LIKE '%\"kind\": \"step_lesson\"%' AND content LIKE '%\"stopReason\": \"completed_with_writes\"%';"
```

Delete lessons whose text contains pseudo-tool XML:

```bash
sqlite3 scrum_memory.db "DELETE FROM memories WHERE content LIKE '%step_lesson%' AND (content LIKE '%tool_request%' OR content LIKE '%tool_call%');"
```

**Backup first:**

```bash
cp scrum_memory.db scrum_memory.db.bak.$(date +%Y%m%d)
```

After bulk delete, restart the backend so in-memory caches refresh. Dev **core block** rows (`dev_core` id suffix) may still contain old bullets; edit or clear via Settings → Memory or delete the core row for your project id if needed.

## Related code

- Policy: [`backend/services/step_lesson_memory.py`](../../backend/services/step_lesson_memory.py)
- Save hook: [`backend/agents/scrum_agent.py`](../../backend/agents/scrum_agent.py) `_save_step_lesson`
- Storage: [`backend/storage/memory_engine.py`](../../backend/storage/memory_engine.py) `save_step_lesson`
