"""RAG observability and rerank."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from backend.bootstrap import initialize
from backend.services.step_diagnostics import StepDiagnosticsTracker
from backend.storage.code_index import _lexical_rerank_hits, build_semantic_sprint_context


def test_lexical_rerank_prefers_query_overlap():
    hits = [
        {"path": "a.dart", "content": "unrelated widget", "score": 0.55},
        {"path": "meal_db.dart", "content": "persist selected meals to local db", "score": 0.45},
    ]
    out = _lexical_rerank_hits("persist meals local db", hits, limit=2)
    assert out[0]["path"] == "meal_db.dart"


def test_tracker_records_retrieval_fields(tmp_path):
    initialize()
    tr = StepDiagnosticsTracker(
        task_id="T-RAG",
        task_title="Test",
        agent="Developer",
        lane_before="In Progress",
        file_path=tmp_path / "step.json",
    )
    tr.record_sprint_retrieval_context(
        context_sources={
            "semanticUsed": True,
            "semanticChunkCount": 2,
            "qdrantIndexChunks": 100,
            "semanticPaths": ["a.dart"],
        },
        semantic_hits=[{"path": "a.dart", "score": 0.8, "source": "hybrid"}],
        retrieval_feedback={"weakHits": 1, "totalHits": 2, "minScore": 0.35},
    )
    tr.record_memory_hits_used(
        [{"id": "m1", "category": "failure", "score": 0.5, "content": "lesson"}]
    )
    payload = tr._build_payload(status="running")
    assert payload["semanticChunkCount"] == 2
    assert payload["semanticHits"][0]["path"] == "a.dart"
    assert payload["memoryHitsUsed"][0]["category"] == "failure"
    assert payload["retrievalFeedback"]["weakHits"] == 1


def test_build_semantic_rerank_when_enabled(monkeypatch):
    initialize()
    from backend.services import workflow_settings as ws_mod

    ws_mod.save_workflow_settings({"enableSemanticRerank": True})
    engine = MagicMock()
    engine.index_status.return_value = {"chunks": 10}
    engine.search.return_value = [
        {"path": "z.dart", "content": "zzz", "score": 0.9, "source": "dense", "denseScore": 0.9, "startLine": 1, "endLine": 2},
        {
            "path": "meal.dart",
            "content": "meal persistence sqlite local",
            "score": 0.5,
            "source": "dense",
            "denseScore": 0.5,
            "startLine": 1,
            "endLine": 2,
        },
    ]
    with patch("backend.storage.code_index.CodeIndexEngine", return_value=engine), patch(
        "backend.storage.code_index.filter_semantic_index_hits", side_effect=lambda h: h
    ):
        block, paths, details = build_semantic_sprint_context(
            {"title": "meal persistence", "description": "local db"},
            max_chars=4000,
        )
    assert paths
    assert details
    assert any(d.get("rerankScore") is not None for d in details)
