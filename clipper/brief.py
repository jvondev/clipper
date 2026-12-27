"""Compact brief and hook suggestions for the agent that picks the cuts."""

from __future__ import annotations

import re

from .util import fmt_clock

_HOOK_WORDS = (
    "never", "always", "secret", "truth", "mistake", "mistakes", "nobody", "everyone", "everything", "nothing",
    "why", "how", "should", "stop", "start", "wrong", "lie", "lies", "rich", "poor", "money", "million", "billion",
    "best", "worst", "biggest", "actually", "really", "need", "warning", "problem", "rule", "lesson", "learned",
)


def hook_score(unit: dict, median_db: float | None = None) -> float:
    """Cheap heuristic salience. The agent decides; this only sorts suggestions."""
    text = unit.get("text", "")
    low = text.lower()
    score = 0.0
    if text.rstrip().endswith("?"):
        score += 1.2
    if "!" in text:
        score += 0.4
    if re.search(r"\d", text):
        score += 0.4
    hits = sum(1 for w in _HOOK_WORDS if w in low)
    score += min(hits, 3) * 0.3
    if unit.get("rms_db") is not None and median_db is not None:
        score += max(-0.5, min(1.0, (unit["rms_db"] - median_db) / 12.0))
    dur = max(0.1, float(unit.get("dur") or (unit.get("end", 0) - unit.get("start", 0))))
    wps = len(text.split()) / dur
    if wps >= 3.2:
        score += 0.2
    score += min(len(text), 140) / 140.0 * 0.5
    return round(score, 2)


def hook_candidates(units: list[dict], n: int = 8) -> list[dict]:
    dbs = [u["rms_db"] for u in units if u.get("rms_db") is not None]
    median_db = sorted(dbs)[len(dbs) // 2] if dbs else None
    scored = [dict(u, score=hook_score(u, median_db)) for u in units]
    scored.sort(key=lambda u: (-u["score"], u["start"]))
    return scored[:n]


def format_brief(units_doc: dict, source: dict, index_doc: dict, *, grep: str | None = None,
                 start: float | None = None, end: float | None = None, limit: int | None = None,
                 show_suggestions: bool = True) -> str:
    media = source.get("media") or index_doc.get("media") or {}
    units = units_doc.get("units", [])
    tmeta = index_doc.get("transcript") or {}
    lines = [
        f"# Brief: {source.get('title') or source.get('name')}  ({source.get('id')})",
        f"duration {fmt_clock(media.get('duration', 0))} | {media.get('width')}x{media.get('height')} @ {media.get('fps')}fps | units {len(units)} | word timings: {'yes' if units_doc.get('has_word_times') else 'no'} | lang {tmeta.get('language') or 'n/a'}",
        "",
    ]
    if not units:
        lines.append("No transcript units yet. Run: clipper index <source> --asr   (or --transcript file.srt)")
        return "\n".join(lines) + "\n"

    shown = 0
    rows = []
    for u in units:
        if start is not None and u["end"] < start:
            continue
        if end is not None and u["start"] > end:
            continue
        if grep and grep.lower() not in u["text"].lower():
            continue
        rows.append(u)
    if limit:
        rows = rows[:limit]
    for u in rows:
        text = u["text"].replace("\n", " ")
        flag = " Q" if u.get("question") else ""
        rms = "" if u.get("rms_db") is None else f" {u['rms_db']:.0f}dB"
        rows_cols = f"{u['id']} | {u['start']:.2f}-{u['end']:.2f} ({u['dur']:.1f}s){rms}{flag} | {text}"
        lines.append(rows_cols)
        shown += 1
    if not shown:
        lines.append("(no units match the filter)")
    if show_suggestions:
        cands = hook_candidates(rows or units, 8)
        if cands:
            lines.append("")
            lines.append("## Hook suggestions (heuristic only; pick by meaning)")
            for u in cands:
                lines.append(f"- {u['id']} score={u['score']} | {u['text'][:150]}")
    lines.append("")
    lines.append("Usage: pick units -> `clipper new <source> --name <slug> --idea \"...\"` -> edit edit.json -> `clipper check <run>` -> `clipper render <run>` -> `clipper qa <run>`.")
    return "\n".join(lines) + "\n"
