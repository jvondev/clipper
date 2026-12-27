"""Edit plan contract: validate the agent-written edit.json and resolve it into a timeline.

An edit references either a transcript unit id (`"unit": "u012"`) or explicit source
seconds (`"start": 12.3, "end": 16.0`). Segments are played in order and become the
output timeline.
"""

from __future__ import annotations

from .transcript import synthesize_words
from .util import clamp

FORMATS = {"vertical": (1080, 1920), "square": (1080, 1080), "landscape": (1920, 1080)}
CROP_MODES = ("auto", "center", "left", "right", "face", "custom")
SFX_NAMES = ("whoosh", "pop", "impact", "riser", "ding", "click")
ROLE_SUGGESTED = ("hook", "tease", "premise", "point", "payoff", "callback", "cta")
KNOWN_TOP = {"version", "source", "title", "idea", "format", "width", "height", "fps", "captions", "audio", "music", "crop", "segments", "sfx", "notes"}
KNOWN_SEG = {"unit", "start", "end", "role", "speed", "caption", "crop", "sfx", "note"}


class EditError(ValueError):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def default_edit(source_id: str, title: str = "", idea: str = "") -> dict:
    return {
        "version": 1,
        "source": source_id,
        "title": title,
        "idea": idea,
        "format": "vertical",
        "fps": 30,
        "captions": {"enabled": True, "preset": "bold"},
        "audio": {"target_lufs": -14.0, "true_peak": -1.0, "fade_ms": 30},
        "music": None,
        "crop": {"mode": "auto", "x": 0.5, "y": 0.5, "zoom": 1.0},
        "segments": [],
    }


def _norm_crop(c, errors: list[str], where: str) -> dict:
    base = {"mode": "auto", "x": 0.5, "y": 0.5, "zoom": 1.0}
    if c is None:
        return base
    if not isinstance(c, dict):
        errors.append(f"{where}: crop must be an object")
        return base
    out = dict(base)
    out.update(c)
    if out["mode"] not in CROP_MODES:
        errors.append(f"{where}: crop.mode must be one of {CROP_MODES}")
        out["mode"] = "auto"
    for k in ("x", "y"):
        if not _is_num(out[k]):
            errors.append(f"{where}: crop.{k} must be a number between 0 and 1")
            out[k] = 0.5
        out[k] = clamp(float(out[k]), 0.0, 1.0)
    if not _is_num(out["zoom"]) or not (1.0 <= float(out["zoom"]) <= 2.0):
        errors.append(f"{where}: crop.zoom must be a number between 1.0 and 2.0")
        out["zoom"] = 1.0
    out["zoom"] = float(out["zoom"])
    return out


def _sfx_list(raw, errors: list[str], where: str) -> list[dict]:
    events: list[dict] = []
    if raw is None:
        return events
    if not isinstance(raw, list):
        errors.append(f"{where}: sfx must be a list")
        return events
    for e in raw:
        if not isinstance(e, dict):
            errors.append(f"{where}: each sfx entry must be an object")
            continue
        name = str(e.get("name", "")).lower()
        if name not in SFX_NAMES:
            errors.append(f"{where}: unknown sfx {name!r}; use one of {SFX_NAMES}")
            continue
        at = e.get("at", 0.0)
        if not _is_num(at) or at < 0:
            errors.append(f"{where}: sfx.at must be a non-negative number of seconds")
            continue
        gain = e.get("gain_db", -8.0)
        if not _is_num(gain):
            gain = -8.0
        events.append({"at": float(at), "name": name, "gain_db": float(gain)})
    return events


def resolve(raw: dict, units_doc: dict, source: dict) -> dict:
    """Validate and resolve an edit plan. Raises EditError with every problem found."""
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(raw, dict):
        raise EditError(["edit plan must be a JSON object"])
    media = source.get("media") or {}
    dur = float(media.get("duration") or 0)
    units_list = units_doc.get("units", []) or []
    by_id = {u["id"]: u for u in units_list}

    if raw.get("version", 1) != 1:
        errors.append("version must be 1")
    unknown_top = sorted(set(raw) - KNOWN_TOP)
    if unknown_top:
        warnings.append("unknown top-level keys: " + ", ".join(unknown_top))
    src_id = raw.get("source")
    if not src_id:
        errors.append("source is required")
    elif src_id != source.get("id"):
        errors.append(f"source {src_id!r} does not match {source.get('id')!r}")

    fmt = raw.get("format", "vertical")
    if fmt not in FORMATS and not (raw.get("width") and raw.get("height")):
        errors.append(f"format must be one of {list(FORMATS)} (or give width and height)")
        fmt = "vertical"
    width = int(raw.get("width") or FORMATS.get(fmt, (1080, 1920))[0])
    height = int(raw.get("height") or FORMATS.get(fmt, (1080, 1920))[1])
    width -= width % 2
    height -= height % 2
    fps = raw.get("fps", 30)
    if not _is_num(fps) or not (15 <= float(fps) <= 60):
        errors.append("fps must be between 15 and 60")
        fps = 30
    fps = int(round(float(fps)))

    cap_raw = raw.get("captions", {})
    if cap_raw is False:
        caps = {"enabled": False, "preset": "bold"}
    elif isinstance(cap_raw, dict):
        caps = {"enabled": bool(cap_raw.get("enabled", True)), "preset": str(cap_raw.get("preset", "bold"))}
    elif cap_raw is True or cap_raw is None:
        caps = {"enabled": True, "preset": "bold"}
    else:
        errors.append("captions must be an object or false")
        caps = {"enabled": True, "preset": "bold"}

    au = raw.get("audio") or {}
    if not isinstance(au, dict):
        errors.append("audio must be an object")
        au = {}
    try:
        target_lufs = float(au.get("target_lufs", -14.0))
        true_peak = float(au.get("true_peak", -1.0))
        fade_ms = float(au.get("fade_ms", 30.0))
    except (TypeError, ValueError):
        errors.append("audio.target_lufs / true_peak / fade_ms must be numbers")
        target_lufs, true_peak, fade_ms = -14.0, -1.0, 30.0
    if not (-30.0 <= target_lufs <= -8.0):
        errors.append("audio.target_lufs must be between -30 and -8")
    if not (-6.0 <= true_peak <= -0.1):
        errors.append("audio.true_peak must be between -6 and -0.1")
    fade_ms = clamp(fade_ms, 0.0, 200.0)

    mu_raw = raw.get("music")
    music = None
    if mu_raw:
        if not isinstance(mu_raw, dict) or not mu_raw.get("file"):
            errors.append('music must be null or {"file": "path", "gain_db": -22, "duck": true}')
        else:
            try:
                gain = float(mu_raw.get("gain_db", -22.0))
            except (TypeError, ValueError):
                errors.append("music.gain_db must be a number")
                gain = -22.0
            music = {"file": str(mu_raw["file"]), "gain_db": gain, "duck": bool(mu_raw.get("duck", True))}

    default_crop = _norm_crop(raw.get("crop"), errors, "crop")
    segs_raw = raw.get("segments")
    if not isinstance(segs_raw, list) or not segs_raw:
        errors.append("segments must be a non-empty list")
        segs_raw = []

    t = 0.0
    resolved_segments: list[dict] = []
    sfx_events: list[dict] = []
    for i, s in enumerate(segs_raw, 1):
        where = f"segment {i}"
        if not isinstance(s, dict):
            errors.append(f"{where}: must be an object")
            continue
        unknown = sorted(set(s) - KNOWN_SEG)
        if unknown:
            warnings.append(f"{where}: unknown keys {unknown}")
        unit_id = s.get("unit")
        unit = None
        if unit_id is not None:
            unit = by_id.get(str(unit_id))
            if unit is None:
                errors.append(f"{where}: unknown unit {unit_id!r} (see transcript.md for ids)")
                continue
        start = s.get("start", unit["start"] if unit else None)
        end = s.get("end", unit["end"] if unit else None)
        if not _is_num(start) or not _is_num(end):
            errors.append(f"{where}: needs a known unit, or numeric start and end")
            continue
        start, end = float(start), float(end)
        if start < 0:
            errors.append(f"{where}: start must be >= 0")
            continue
        if end <= start:
            errors.append(f"{where}: end must be greater than start")
            continue
        if dur and end > dur + 0.05:
            warnings.append(f"{where}: end {end:.2f}s is past source end {dur:.2f}s; clamped")
            end = dur
        if end - start > 90:
            warnings.append(f"{where}: segment is longer than 90 seconds")
        speed = s.get("speed", 1.0)
        if not _is_num(speed) or not (0.5 <= float(speed) <= 2.0):
            errors.append(f"{where}: speed must be between 0.5 and 2.0")
            speed = 1.0
        speed = float(speed)
        role = str(s.get("role") or "").strip().lower() or None
        if role and role not in ROLE_SUGGESTED:
            warnings.append(f"{where}: role {role!r} is not in {ROLE_SUGGESTED} (free text is allowed)")
        crop_in = s.get("crop")
        crop = _norm_crop({**default_crop, **crop_in} if isinstance(crop_in, dict) else default_crop, errors, where)
        caption_on = bool(s.get("caption", True))
        seg_sfx = _sfx_list(s.get("sfx"), errors, where)

        out_dur = (end - start) / speed
        t_start = t
        t_end = t + out_dur

        src_words: list[dict] = []
        if unit:
            src_words = list(unit.get("words") or [])
        else:
            for u in units_list:
                if u["end"] > start and u["start"] < end:
                    src_words.extend(u.get("words") or [])
        if not src_words and unit:
            src_words = synthesize_words(unit["text"], start, end)
        words_out = []
        for w in sorted(src_words, key=lambda x: x["s"]):
            ws = max(float(w["s"]), start)
            we = min(float(w["e"]), end)
            if we - ws < 0.04:
                continue
            words_out.append(
                {
                    "w": str(w["w"]).strip(),
                    "s": round(t_start + (ws - start) / speed, 3),
                    "e": round(t_start + (we - start) / speed, 3),
                }
            )
        if not words_out and caps["enabled"] and caption_on:
            warnings.append(f"{where}: no transcript words, captions will be skipped for this segment")

        for ev in seg_sfx:
            at = clamp(t_start + ev["at"], t_start, max(t_start, t_end - 0.05))
            sfx_events.append({"at": round(at, 3), "name": ev["name"], "gain_db": ev["gain_db"], "from": f"s{i}"})

        resolved_segments.append(
            {
                "id": f"s{i}",
                "unit": str(unit_id) if unit_id is not None else None,
                "role": role,
                "src_start": round(start, 3),
                "src_end": round(end, 3),
                "speed": speed,
                "t_start": round(t_start, 3),
                "t_end": round(t_end, 3),
                "crop": crop,
                "caption": caption_on,
                "words": words_out,
            }
        )
        t = t_end

    for ev in _sfx_list(raw.get("sfx"), errors, "sfx"):
        sfx_events.append(
            {"at": round(clamp(ev["at"], 0.0, max(0.0, t - 0.02)), 3), "name": ev["name"], "gain_db": ev["gain_db"], "from": "top"}
        )

    if errors:
        raise EditError(errors)

    return {
        "version": 1,
        "source": src_id,
        "title": raw.get("title") or "",
        "idea": raw.get("idea") or "",
        "width": width,
        "height": height,
        "fps": fps,
        "total": round(t, 3),
        "captions": caps,
        "audio": {"target_lufs": round(target_lufs, 2), "true_peak": round(true_peak, 2), "fade_ms": round(fade_ms, 1)},
        "music": music,
        "segments": resolved_segments,
        "sfx_events": sorted(sfx_events, key=lambda x: x["at"]),
        "warnings": warnings,
    }


def cut_inside_word(cut: float, words: list[dict], margin: float = 0.03) -> dict | None:
    for w in words:
        if w["s"] + margin < cut < w["e"] - margin:
            return w
    return None


def find_mid_word_cuts(resolved: dict, units_doc: dict) -> list[dict]:
    """Source-time boundaries that fall inside a spoken word."""
    units = units_doc.get("units", []) or []
    hits = []
    for seg in resolved.get("segments", []):
        for side in ("start", "end"):
            cut = seg["src_start"] if side == "start" else seg["src_end"]
            for u in units:
                if u["end"] < cut - 2 or u["start"] > cut + 2:
                    continue
                w = cut_inside_word(cut, u.get("words") or [])
                if w:
                    hits.append({"segment": seg["id"], "side": side, "cut": cut, "word": w["w"], "word_start": w["s"], "word_end": w["e"]})
                    break
    return hits


def plan_summary(resolved: dict) -> dict:
    segs = resolved.get("segments", [])
    return {
        "source": resolved.get("source"),
        "title": resolved.get("title"),
        "idea": resolved.get("idea"),
        "total": resolved.get("total"),
        "segments": len(segs),
        "units": [s.get("unit") for s in segs],
        "roles": [s.get("role") for s in segs],
        "resolution": f"{resolved.get('width')}x{resolved.get('height')}@{resolved.get('fps')}",
        "captions": resolved.get("captions"),
    }
