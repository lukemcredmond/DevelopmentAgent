"""Truncation footers with re-read hints (GJC/claw read semantics, narrow port)."""

from __future__ import annotations

from typing import Optional, Tuple


def _line_stats(text: str) -> Tuple[int, int]:
    body = str(text or "")
    lines = body.splitlines() if body else []
    return len(lines), len(body.encode("utf-8", errors="replace"))


def append_read_file_footer(
    content: str,
    *,
    path: str,
    offset: Optional[int] = None,
    limit: Optional[int] = None,
    truncated: bool = False,
) -> str:
    body = str(content or "")
    total_lines, total_bytes = _line_stats(body)
    shown_start = int(offset or 1)
    if shown_start < 1:
        shown_start = 1
    shown_end = shown_start + max(0, total_lines - 1)
    if limit is not None and int(limit) > 0:
        shown_end = min(shown_end, shown_start + int(limit) - 1)
    footer = (
        f"\n[read_file footer] path={path} totalLines={total_lines} totalBytes={total_bytes} "
        f"shownLines={shown_start}-{shown_end}"
    )
    if truncated or (limit and total_lines > int(limit)):
        next_off = shown_end + 1
        footer += f" truncated=true re-read: read_file path={path!r} offset={next_off} limit=200"
    else:
        footer += f" re-read: read_file path={path!r} offset=1 limit={max(total_lines, 1)}"
    footer += "]"
    if footer.strip() in body:
        return body
    return body + footer


def append_grep_footer(
    content: str,
    *,
    pattern: str,
    truncated: bool = False,
    shown_lines: Optional[int] = None,
) -> str:
    body = str(content or "")
    total_lines, _ = _line_stats(body)
    footer = (
        f"\n[grep footer] pattern={pattern[:80]!r} matchLines={total_lines}"
    )
    if shown_lines is not None:
        footer += f" shownLines={shown_lines}"
    if truncated:
        footer += " truncated=true hint: narrow pattern or add path/limit"
    footer += "]"
    if "[grep footer]" in body:
        return body
    return body + footer