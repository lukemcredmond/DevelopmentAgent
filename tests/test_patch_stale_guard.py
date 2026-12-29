"""Stale-version apply_patch guard."""

from __future__ import annotations

import os
import time

import pytest

from backend import state
from backend.workspace.files import apply_workspace_patch, record_step_file_read


@pytest.fixture
def workspace_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setattr(state, "ACTIVE_SPRINT_TASK_ID", "t1")
    state.STEP_FILE_READS.clear()
    state.STEP_FILE_READ_META.clear()
    yield tmp_path


def test_apply_patch_rejected_after_mtime_change(workspace_tmp):
    path = "foo.txt"
    fpath = workspace_tmp / path
    fpath.write_text("alpha\nbeta\n", encoding="utf-8")
    record_step_file_read(path, "alpha\nbeta\n")
    time.sleep(0.05)
    fpath.write_text("alpha\nCHANGED\n", encoding="utf-8")
    out = apply_workspace_patch(path, "alpha", "alpha\nomega\n")
    assert out.startswith("Error:")
    assert "changed on disk" in out