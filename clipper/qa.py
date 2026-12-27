"""QA: deterministic checks on the rendered clip against the edit plan."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .acquire import load_source
from .edit import find_mid_word_cuts
from .ffmpeg import find_tool, probe_summary, run_capture
from .render import crop_fractions
from .transcript import load_units
from .util import now_iso, read_json, write_json


def measure_loudness(path) -> dict:
    args = [find_tool("ffmpeg"), "-hide_banner", "-nostdin", "-i", str(path), "-vn", "-af", "loudnorm=print_format=json", "-f", "null", "-"]
    code, _out, err = run_capture(args, timeout=300)
    if code != 0:
        return {}
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", err, re.S)
    if not m:
        return {}
    try:
        d = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {}
    out = {}
    for k in ("input_i", "input_tp", "input_lra", "input_thresh"):
        try:
            out[k] = float(d.get(k))
        except (TypeError, ValueError):
            pass
    return out


def _run_filter(path, *, vf=None, af=None, timeout=300) -> str:
    args = [find_tool("ffmpeg"), "-hide_banner", "-nostdin", "-i", str(path)]
    if vf:
        args += ["-vf", vf, "-an"]
    elif af:
        args += ["-vn", "-af", af]
    args += ["-f", "null", "-"]
    _code, _out, err = run_capture(args, timeout=timeout)
    return err


def detect_black(path, min_dur: float = 0.2) -> list[dict]:
    err = _run_filter(path, vf=f"blackdetect=d={min_dur}:pix_th=0.10")
    starts = [float(x) for x in re.findall(r"black_start:([0-9.]+)", err)]
    ends = [float(x) for x in re.findall(r"black_end:([0-9.]+)", err)]
    durs = [float(x) for x in re.findall(r"black_duration:([0-9.]+)", err)]
    return [{"start": s, "end": e, "duration": d} for s, e, d in zip(starts, ends, durs, strict=False)]


def detect_freeze(path, noise: float = 0.003, min_dur: float = 1.2) -> list[dict]:
    err = _run_filter(path, vf=f"freezedetect=n={noise}:d={min_dur}")
    starts = [float(x) for x in re.findall(r"freeze_start:\s*([0-9.]+)", err)]
    ends = [float(x) for x in re.findall(r"freeze_end:\s*([0-9.]+)", err)]
    durs = [float(x) for x in re.findall(r"freeze_duration:\s*([0-9.]+)", err)]
    out = []
    for i, d in enumerate(durs):
        s = starts[i] if i < len(starts) else None
        e = ends[i] if i < len(ends) else None
        out.append({"start": s, "end": e, "duration": d})
    return out


def detect_silence(path, noise_db: float = -45.0, min_dur: float = 1.0) -> list[dict]:
    err = _run_filter(path, af=f"silencedetect=noise={noise_db}dB:d={min_dur}")
    starts = [float(x) for x in re.findall(r"silence_start:\s*(-?[0-9.]+)", err)]
    pairs = re.findall(r"silence_end:\s*([0-9.]+)\s*\|\s*silence_duration:\s*([0-9.]+)", err)
    out = []
    for i, (e, d) in enumerate(pairs):
        s = starts[i] if i < len(starts) else max(0.0, float(e) - float(d))
        out.append({"start": round(max(0.0, s), 3), "end": round(float(e), 3), "duration": round(float(d), 3)})
    return out


def _ass_clock(t: str) -> float:
    h, m, s = t.strip().split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def parse_ass_events(path) -> list[dict]:
    events = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.startswith("Dialogue:"):
            continue
        parts = line.split(",", 9)
        if len(parts) < 10:
            continue
        try:
            events.append({"start": _ass_clock(parts[1]), "end": _ass_clock(parts[2]), "text": parts[9]})
        except ValueError:
            continue
    return events


def _crop_covers_face(seg, faces, src_w, src_h, out_w, out_h) -> bool | None:
    """True/False when measurable, None when there is no face data for the segment."""
    xs = [float(f["x"]) for f in faces if f.get("x") is not None and (seg["src_start"] - 1.0) <= float(f.get("t", -1)) <= (seg["src_end"] + 1.0)]
    if not xs:
        return None
    if seg["crop"].get("mode", "auto") not in ("auto", "face"):
        return True
    if src_h <= 0 or src_w <= 0:
        return None
    src_ar = src_w / src_h
    out_ar = out_w / out_h
    if src_ar <= out_ar + 1e-6:
        return True  # full source width is visible
    fx, _fy = crop_fractions(seg["crop"], src_w, src_h, out_w, out_h, faces, seg["src_start"], seg["src_end"])
    scaled_w = out_h * src_ar
    slack = scaled_w - out_w
    if slack <= 1e-6:
        return True
    left = fx * slack / scaled_w
    right = (fx * slack + out_w) / scaled_w
    xs.sort()
    med = xs[len(xs) // 2]
    return (left + 0.005) <= med <= (right - 0.005)


def run_qa(home, run_id: str, *, log=print) -> dict:
    home = Path(home)
    run_dir = home / "runs" / run_id
    resolved = read_json(run_dir / "edit.resolved.json")
    render_info = read_json(run_dir / "render.json")
    source = load_source(home, resolved["source"])
    units_doc = load_units(home, resolved["source"])
    idx_path = home / "sources" / resolved["source"] / "index.json"
    index_doc = read_json(idx_path) if idx_path.exists() else {}
    faces = index_doc.get("faces") or []
    media = source.get("media") or {}

    out_path = Path(render_info["out"])
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str, severity: str = "fail", **extra):
        c = {"name": name, "ok": bool(ok), "severity": severity, "detail": detail}
        c.update(extra)
        checks.append(c)

    if not out_path.exists() or out_path.stat().st_size < 1000:
        add("file", False, f"output missing or too small: {out_path}")
        report = {"run": run_id, "status": "fail", "checked_at": now_iso(), "checks": checks, "warnings": resolved.get("warnings", [])}
        write_json(run_dir / "qa.json", report)
        return report

    probe = probe_summary(out_path)
    exp_w, exp_h, exp_fps = int(render_info["width"]), int(render_info["height"]), float(render_info["fps"])
    exp_dur = float(resolved["total"])

    spec_ok = (
        probe["width"] == exp_w
        and probe["height"] == exp_h
        and abs(probe["fps"] - exp_fps) <= 0.02
        and probe["vcodec"] == "h264"
    )
    add("video_spec", spec_ok, f"{probe['width']}x{probe['height']}@{probe['fps']}fps {probe['vcodec']} (expected {exp_w}x{exp_h}@{exp_fps}fps h264)")
    audio_ok = bool(probe["has_audio"]) and probe["acodec"] == "aac" and probe["audio_channels"] == 2
    add("audio_spec", audio_ok, f"{probe['acodec']} {probe['audio_channels']}ch {probe['audio_rate']}Hz")
    dur_ok = abs(probe["duration"] - exp_dur) <= 0.6
    add("duration", dur_ok, f"{probe['duration']:.2f}s (planned {exp_dur:.2f}s)")

    loud = measure_loudness(out_path)
    target_i = float(resolved["audio"]["target_lufs"])
    target_tp = float(resolved["audio"]["true_peak"])
    meas_i = loud.get("input_i")
    meas_tp = loud.get("input_tp")
    loud_ok = meas_i is not None and abs(meas_i - target_i) <= 2.0 and (meas_tp is None or meas_tp <= target_tp + 0.6)
    add(
        "loudness",
        loud_ok,
        f"integrated {meas_i} LUFS (target {target_i}), true peak {meas_tp} dBTP (target {target_tp})",
        measured_lufs=meas_i,
        measured_tp=meas_tp,
    )

    blacks = detect_black(out_path, 0.2)
    bad_black = [b for b in blacks if b["duration"] > 0.3]
    add("black_frames", not bad_black, f"{len(bad_black)} black intervals > 0.3s", value=bad_black)

    freezes = detect_freeze(out_path, 0.003, 1.2)
    bad_freeze = [f for f in freezes if f["duration"] >= 1.5]
    add("freeze", not bad_freeze, f"{len(bad_freeze)} frozen intervals >= 1.5s", value=bad_freeze)

    silences = detect_silence(out_path, -45.0, 1.0)
    bad_sil = [s for s in silences if s["duration"] >= 1.6]
    add("dead_air", not bad_sil, f"longest silence {max((s['duration'] for s in silences), default=0.0):.2f}s (max 1.6s)", value=bad_sil)

    mid = find_mid_word_cuts(resolved, units_doc)
    add("mid_word_cut", not mid, f"{len(mid)} boundaries inside a word", value=mid)

    src_w, src_h = int(media.get("width") or 0), int(media.get("height") or 0)
    face_bad = []
    checked_faces = 0
    for seg in resolved["segments"]:
        res = _crop_covers_face(seg, faces, src_w, src_h, exp_w, exp_h)
        if res is not None:
            checked_faces += 1
            if not res:
                face_bad.append(seg["id"])
    if checked_faces:
        add("face_in_frame", not face_bad, f"{len(face_bad)} segments crop out the main face of {checked_faces} checked", value=face_bad)
    else:
        add("face_in_frame", True, "no face data (skipped; crop falls back to centre)", severity="info")

    if resolved["captions"]["enabled"]:
        ass_path = run_dir / "captions.ass"
        events = parse_ass_events(ass_path) if ass_path.exists() else []
        cap_ok = bool(events) and all(0 <= e["start"] < e["end"] <= probe["duration"] + 0.35 for e in events) and all((e["end"] - e["start"]) >= 0.04 for e in events)
        add("captions", cap_ok, f"{len(events)} caption events within [0, {probe['duration']:.2f}s]")
    else:
        add("captions", True, "captions disabled", severity="info")

    failed = [c for c in checks if not c["ok"] and c["severity"] == "fail"]
    report = {
        "run": run_id,
        "status": "pass" if not failed else "fail",
        "checked_at": now_iso(),
        "output": str(out_path),
        "duration": probe["duration"],
        "checks": checks,
        "warnings": resolved.get("warnings", []),
    }
    write_json(run_dir / "qa.json", report)
    log(f"[qa] {report['status'].upper()}: {len(checks)} checks, {len(failed)} failed")
    for c in checks:
        if not c["ok"]:
            log(f"[qa]   FAIL {c['name']}: {c['detail']}")
    return report
