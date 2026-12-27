"""Transcript handling: subtitle files (SRT/VTT) and word-level JSON, plus unit building."""

from __future__ import annotations

import re
from pathlib import Path

from .util import read_json

_TIME_RE = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[.,](\d{1,3})")
_TAG_RE = re.compile(r"<[^>]+>")
SENT_END = re.compile(r"[.!?\u2026][\"')\]]*$")


def _clock_to_sec(text: str) -> float:
    m = _TIME_RE.search(text)
    if not m:
        raise ValueError(f"bad cue timestamp: {text!r}")
    h, mi, s, frac = m.groups()
    return int(h) * 3600 + int(mi) * 60 + int(s) + int(frac.ljust(3, "0")) / 1000.0


def _clean_text(text: str) -> str:
    text = _TAG_RE.sub("", text)
    text = text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&nbsp;", " ")
    return " ".join(text.split())


def parse_srt(text: str) -> list[dict]:
    cues = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        arrow_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if arrow_idx is None:
            continue
        left, right = lines[arrow_idx].split("-->", 1)
        try:
            start = _clock_to_sec(left)
            end = _clock_to_sec(right.split()[0])
        except ValueError:
            continue
        body = _clean_text(" ".join(lines[arrow_idx + 1 :]))
        if body and end > start:
            cues.append({"start": round(start, 3), "end": round(end, 3), "text": body})
    return cues


def parse_vtt(text: str) -> list[dict]:
    cues = []
    lines = text.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        ln = lines[i].strip()
        if "-->" in ln:
            left, right = ln.split("-->", 1)
            try:
                start = _clock_to_sec(left)
                end = _clock_to_sec(right.split()[0])
            except ValueError:
                i += 1
                continue
            i += 1
            body_lines = []
            while i < len(lines) and lines[i].strip():
                body_lines.append(lines[i].strip())
                i += 1
            body = _clean_text(" ".join(body_lines))
            if body and end > start:
                cues.append({"start": round(start, 3), "end": round(end, 3), "text": body})
        i += 1
    return cues


def _norm_word_list(raw: list) -> list[dict]:
    words = []
    for item in raw:
        if isinstance(item, dict):
            w = str(item.get("w") or item.get("word") or item.get("text") or "").strip()
            s = item.get("s", item.get("start"))
            e = item.get("e", item.get("end"))
            if not w or s is None or e is None:
                continue
            words.append({"w": w, "s": round(float(s), 3), "e": round(float(e), 3)})
    words.sort(key=lambda x: x["s"])
    return words


def load_transcript_file(path) -> tuple[str, list]:
    """Returns ("words", [...]) or ("cues", [...]). Supports .srt, .vtt, .json, or a
    JSON document saved earlier as units.json ({"units": [...]}) -> cues."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"transcript not found: {p}")
    suffix = p.suffix.lower()
    if suffix == ".srt":
        return "cues", parse_srt(p.read_text(encoding="utf-8", errors="replace"))
    if suffix == ".vtt":
        return "cues", parse_vtt(p.read_text(encoding="utf-8", errors="replace"))
    if suffix == ".json":
        doc = read_json(p)
        if isinstance(doc, dict) and "units" in doc:
            # reuse an existing units file: words if present, else cues
            units = doc["units"]
            if any(u.get("words") for u in units):
                words = []
                for u in units:
                    for w in u.get("words") or []:
                        if w.get("s") is not None and w.get("e") is not None:
                            words.append({"w": w["w"], "s": float(w["s"]), "e": float(w["e"])})
                return "words", words
            return "cues", [{"start": u["start"], "end": u["end"], "text": u["text"]} for u in units]
        if isinstance(doc, dict) and "words" in doc:
            return "words", _norm_word_list(doc["words"])
        if isinstance(doc, dict) and "cues" in doc:
            return "cues", [
                {"start": float(c["start"]), "end": float(c["end"]), "text": str(c["text"]).strip()}
                for c in doc["cues"]
            ]
        if isinstance(doc, dict) and "segments" in doc:  # whisper-style output
            cues = []
            for seg in doc["segments"]:
                cues.append({"start": float(seg["start"]), "end": float(seg["end"]), "text": str(seg.get("text", "")).strip()})
            return "cues", [c for c in cues if c["text"] and c["end"] > c["start"]]
        if isinstance(doc, list):
            if doc and isinstance(doc[0], dict) and ("w" in doc[0] or "word" in doc[0]):
                return "words", _norm_word_list(doc)
            cues = [
                {"start": float(c["start"]), "end": float(c["end"]), "text": str(c.get("text", "")).strip()}
                for c in doc
                if isinstance(c, dict) and "start" in c and "end" in c
            ]
            return "cues", [c for c in cues if c["text"] and c["end"] > c["start"]]
    raise ValueError(f"unsupported transcript format: {p.suffix} (use .srt, .vtt or .json with timings)")


def snap_to_speech(start: float, end: float, speech_segments: list, duration: float, max_gap: float = 0.35):
    """Extend a unit to the closest speech boundary when it is within max_gap."""
    s, e = float(start), float(end)
    for a, b in speech_segments:
        if a - 0.02 <= s <= b:
            if s - a <= max_gap:
                s = a
            break
    for a, b in speech_segments:
        if a <= e <= b + 0.02:
            if b - e <= max_gap:
                e = b
            break
    s = max(0.0, s)
    e = min(duration, e)
    return round(s, 3), round(e, 3)


def _finalize_units(units: list[dict], duration: float, loud_frames: list[float] | None, speech_segments: list) -> list[dict]:
    """Snap boundaries, assign ids, compute simple per-unit signals."""
    out = []
    prev_end = 0.0
    for u in units:
        s, e = snap_to_speech(u["start"], u["end"], speech_segments, duration) if speech_segments else (
            max(0.0, round(float(u["start"]), 3)),
            min(duration, round(float(u["end"]), 3)),
        )
        if e - s < 0.08:
            continue
        words = []
        for w in u.get("words") or []:
            ws = max(float(w["s"]), s)
            we = min(float(w["e"]), e)
            if we - ws >= 0.03 and str(w.get("w", "")).strip():
                words.append({"w": str(w["w"]).strip(), "s": round(ws, 3), "e": round(we, 3)})
        text = (u.get("text") or " ".join(w["w"] for w in words)).strip()
        if not text:
            continue
        rms = None
        if loud_frames:
            i0 = int(round(s * 10))
            i1 = max(i0 + 1, int(round(e * 10)))
            vals = [d for d in loud_frames[i0:i1] if d > -100.0]
            if vals:
                rms = round(sum(vals) / len(vals), 1)
        out.append(
            {
                "id": "",
                "start": s,
                "end": e,
                "text": text,
                "words": words,
                "rms_db": rms,
                "question": text.rstrip().endswith("?"),
                "pause_before": round(max(0.0, s - prev_end), 2),
                "dur": round(e - s, 2),
            }
        )
        prev_end = e
    for i, u in enumerate(out, 1):
        u["id"] = f"u{i:03d}"
    return out


def build_units_from_words(words: list[dict], speech_segments: list, duration: float, loud_frames=None) -> list[dict]:
    """Group words into sentence-like units by punctuation, pause (>0.9s), duration (>14s) or size."""
    words = sorted((w for w in words if str(w.get("w", "")).strip()), key=lambda x: x["s"])
    units: list[dict] = []
    cur: list[dict] = []

    def flush():
        if cur:
            units.append(
                {
                    "start": cur[0]["s"],
                    "end": cur[-1]["e"],
                    "text": " ".join(w["w"] for w in cur),
                    "words": [dict(w) for w in cur],
                }
            )
            cur.clear()

    for raw in words:
        w = {"w": str(raw["w"]).strip(), "s": round(float(raw["s"]), 3), "e": round(float(raw["e"]), 3)}
        if w["e"] <= w["s"]:
            w["e"] = round(w["s"] + 0.08, 3)
        if cur:
            gap = w["s"] - cur[-1]["e"]
            span = w["e"] - cur[0]["s"]
            chars = sum(len(x["w"]) for x in cur) + len(cur) + len(w["w"])
            if gap > 0.9 or span > 14.0 or chars > 280:
                flush()
        cur.append(w)
        if SENT_END.search(w["w"]):
            flush()
    flush()
    return _finalize_units(units, duration, loud_frames, speech_segments)


def build_units_from_cues(cues: list[dict], speech_segments: list, duration: float, loud_frames=None) -> list[dict]:
    """One unit per subtitle cue (no word-level timings; words are synthesized at edit resolution)."""
    units = []
    for c in cues:
        text = " ".join(str(c.get("text", "")).split())
        if not text:
            continue
        units.append({"start": float(c["start"]), "end": float(c["end"]), "text": text, "words": []})
    return _finalize_units(units, duration, loud_frames, speech_segments)


def load_units(home, source_id: str) -> dict:
    path = Path(home) / "sources" / source_id / "units.json"
    if not path.exists():
        return {"version": 1, "source": source_id, "has_word_times": False, "units": []}
    return read_json(path)


def units_by_id(units_doc: dict) -> dict[str, dict]:
    return {u["id"]: u for u in units_doc.get("units", [])}


def synthesize_words(text: str, start: float, end: float) -> list[dict]:
    """Spread tokens proportionally across [start, end] when no word timings exist."""
    tokens = [t for t in re.split(r"\s+", text.strip()) if t]
    if not tokens or end <= start:
        return []
    weights = [len(t) + 1 for t in tokens]
    total = float(sum(weights))
    span = end - start
    out = []
    t = start
    for tok, wt in zip(tokens, weights, strict=True):
        dur = span * wt / total
        out.append({"w": tok, "s": round(t, 3), "e": round(t + dur, 3)})
        t += dur
    return out


def render_transcript_md(source: dict, units_doc: dict, index_doc: dict) -> str:
    u_meta = index_doc.get("transcript", {})
    dur = float(source.get("media", {}).get("duration") or 0)
    lines = [
        f"# Transcript: {source.get('title') or source.get('name')}",
        "",
        f"- source: `{source.get('id')}`",
        f"- duration: {dur:.1f}s ({dur / 60:.1f} min)",
        f"- units: {len(units_doc.get('units', []))}",
        f"- word timings: {'yes' if units_doc.get('has_word_times') else 'no'}",
        f"- language: {u_meta.get('language') or 'n/a'}",
        f"- transcript origin: {u_meta.get('kind', 'none')}",
        "",
        "| unit | start | end | dur | dB | text |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for u in units_doc.get("units", []):
        text = u["text"].replace("|", "/").replace("\n", " ")
        start = f"{u['start']:.2f}"
        end = f"{u['end']:.2f}"
        rms = "" if u.get("rms_db") is None else f"{u['rms_db']:.1f}"
        q = " (?)" if u.get("question") else ""
        lines.append(f"| {u['id']} | {start} | {end} | {u['dur']:.1f}s | {rms} | {text}{q} |")
    return "\n".join(lines) + "\n"


def render_transcript_txt(units_doc: dict) -> str:
    out = []
    for u in units_doc.get("units", []):
        out.append(f"{u['id']}\t{u['start']:.2f}\t{u['end']:.2f}\t{u['text']}")
    return "\n".join(out) + ("\n" if out else "")
