"""Automatic repair: read qa.json, apply minimal fixes to edit.json, re-render and re-check."""

from __future__ import annotations

from pathlib import Path

from .acquire import load_source
from .edit import find_mid_word_cuts
from .qa import run_qa
from .render import render_run
from .transcript import load_units
from .util import clamp, read_json, write_json

REPAIRABLE = ("mid_word_cut", "dead_air", "face_in_frame", "loudness")


def _trim_dead_air(segs_raw: list[dict], resolved_segs: list[dict]) -> list[str]:
    applied = []
    for rs, rv in zip(segs_raw, resolved_segs, strict=True):
        ws = rv.get("words") or []
        if not ws:
            continue
        first_src = rv["src_start"] + (ws[0]["s"] - rv["t_start"]) * rv["speed"]
        last_src = rv["src_start"] + (ws[-1]["e"] - rv["t_start"]) * rv["speed"]
        changed = False
        if first_src - rv["src_start"] > 0.25:
            rs["start"] = round(first_src - 0.06, 3)
            changed = True
        if rv["src_end"] - last_src > 0.30:
            rs["end"] = round(last_src + 0.10, 3)
            changed = True
        if changed:
            applied.append(f"{rv['id']} trimmed leading/trailing silence")
    return applied


def repair_run(home, run_id: str, *, max_attempts: int = 2, log=print) -> dict:
    home = Path(home)
    run_dir = home / "runs" / run_id
    history: list[dict] = []
    for attempt in range(max_attempts + 1):
        qa_path = run_dir / "qa.json"
        if not qa_path.exists():
            run_qa(home, run_id, log=log)
        qa = read_json(qa_path)
        if qa.get("status") == "pass":
            return {"status": "pass", "attempts": attempt, "history": history}
        failed = {c["name"] for c in qa.get("checks", []) if not c["ok"] and c.get("severity") == "fail"}
        fixable = failed & set(REPAIRABLE)
        if not fixable:
            return {"status": "unrepairable", "failed": sorted(failed), "attempts": attempt, "history": history}

        raw = read_json(run_dir / "edit.json")
        resolved = read_json(run_dir / "edit.resolved.json")
        source = load_source(home, raw["source"])
        units_doc = load_units(home, raw["source"])
        duration = float((source.get("media") or {}).get("duration") or 0)
        segs_raw = raw.get("segments") or []
        segs_res = resolved.get("segments") or []
        if len(segs_raw) != len(segs_res):
            return {"status": "unrepairable", "failed": sorted(failed), "reason": "segment count mismatch", "attempts": attempt, "history": history}

        for rs, rv in zip(segs_raw, segs_res, strict=True):
            rs["start"] = rv["src_start"]
            rs["end"] = rv["src_end"]

        applied: list[str] = []

        if "mid_word_cut" in fixable:
            hits = find_mid_word_cuts(resolved, units_doc)
            by_seg: dict[str, list] = {}
            for h in hits:
                by_seg.setdefault(h["segment"], []).append(h)
            for i, rv in enumerate(segs_res):
                for h in by_seg.get(rv["id"], []):
                    rs = segs_raw[i]
                    if h["side"] == "start":
                        new_start = clamp(h["word_start"], 0.0, duration)
                        rs["start"] = round(new_start, 3)
                        applied.append(f"{rv['id']} start {h['cut']:.2f}->{rs['start']:.2f} (was inside '{h['word']}')")
                    else:
                        new_end = clamp(h["word_end"], 0.0, duration)
                        rs["end"] = round(new_end, 3)
                        applied.append(f"{rv['id']} end {h['cut']:.2f}->{rs['end']:.2f} (was inside '{h['word']}')")

        if "dead_air" in fixable:
            applied += _trim_dead_air(segs_raw, segs_res)

        if "face_in_frame" in fixable:
            c = next((c for c in qa["checks"] if c["name"] == "face_in_frame" and not c["ok"]), None)
            for sid in (c or {}).get("value") or []:
                try:
                    idx = int(str(sid)[1:]) - 1
                except ValueError:
                    continue
                if 0 <= idx < len(segs_raw):
                    zoom = float(segs_res[idx]["crop"].get("zoom", 1.0))
                    segs_raw[idx]["crop"] = {"mode": "center", "x": 0.5, "y": 0.5, "zoom": zoom}
                    applied.append(f"{sid} crop -> center")

        if "loudness" in fixable:
            c = next((c for c in qa["checks"] if c["name"] == "loudness"), None)
            measured = (c or {}).get("measured_lufs")
            if measured is not None:
                audio = raw.setdefault("audio", {})
                old = float(audio.get("target_lufs", -14.0))
                new = round(clamp(old + (old - float(measured)), -24.0, -9.0), 1)
                if abs(new - old) >= 0.2:
                    audio["target_lufs"] = new
                    applied.append(f"target_lufs {old}->{new} (measured {measured})")

        if not applied:
            return {"status": "unrepairable", "failed": sorted(failed), "attempts": attempt, "history": history}

        backup = run_dir / "edit.original.json"
        if not backup.exists():
            write_json(backup, read_json(run_dir / "edit.json"))
        write_json(run_dir / "edit.json", raw)
        history.append({"attempt": attempt + 1, "applied": applied})
        log(f"[repair] attempt {attempt + 1}: " + "; ".join(applied))

        prev_mode = "preview"
        rj = run_dir / "render.json"
        if rj.exists():
            prev_mode = read_json(rj).get("mode", "preview")
        render_run(home, run_dir, preview=(prev_mode == "preview"), log=log)
        run_qa(home, run_id, log=log)

    final = read_json(run_dir / "qa.json")
    return {"status": final.get("status"), "attempts": max_attempts, "history": history}
