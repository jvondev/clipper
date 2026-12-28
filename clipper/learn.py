"""Simple learning loop: aggregate metrics per edit feature, fit shrunk weights, score edits.

No ML dependency: empirical-Bayes group means in log-views space (plus an optional
retention-curve summary when YouTube retention data exists), falling back to a
transparent heuristic when there is no data yet.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from . import ledger
from .transcript import load_units, units_by_id
from .util import now_iso, read_json, write_json


def _bucket_duration(sec: float) -> str:
    if sec < 20:
        return "short_<20s"
    if sec <= 35:
        return "mid_20_35s"
    if sec <= 55:
        return "mid_36_55s"
    return "long_>55s"


def _bucket_segments(n: int) -> str:
    if n <= 1:
        return "one"
    if n <= 3:
        return "two_three"
    if n <= 6:
        return "four_six"
    return "many"


def summarize_retention(curve: list) -> dict | None:
    """Summarize a retention curve [{elapsed 0..1, watch_ratio}] into avg + checkpoints."""
    pts = []
    for c in curve or []:
        try:
            if c.get("watch_ratio") is None or c.get("elapsed") is None:
                continue
            pts.append((float(c["elapsed"]), float(c["watch_ratio"])))
        except (TypeError, ValueError, AttributeError):
            continue
    if not pts:
        return None
    pts.sort()

    def _at(x: float) -> float:
        return min(pts, key=lambda p: abs(p[0] - x))[1]

    return {
        "points": len(pts),
        "avg": round(sum(w for _, w in pts) / len(pts), 4),
        "at_25": round(_at(0.25), 4),
        "at_50": round(_at(0.5), 4),
        "at_75": round(_at(0.75), 4),
    }


def features_from_edit(home, edit: dict) -> dict:
    segs = edit.get("segments") or []
    roles = [str(s.get("role") or "").lower() for s in segs]
    caps = edit.get("captions")
    preset = (caps.get("preset") if isinstance(caps, dict) else None) or ("off" if caps is False else "bold")
    n_sfx = len(edit.get("sfx") or []) + sum(len(s.get("sfx") or []) for s in segs)
    total = 0.0
    speeds = []
    for s in segs:
        speeds.append(float(s.get("speed", 1.0) or 1.0))
    try:
        src = edit.get("source")
        by_id = units_by_id(load_units(home, src)) if src else {}
        for s in segs:
            u = by_id.get(str(s.get("unit")))
            st = s.get("start", u["start"] if u else None)
            en = s.get("end", u["end"] if u else None)
            if st is not None and en is not None:
                total += (float(en) - float(st)) / float(s.get("speed", 1.0) or 1.0)
    except Exception:
        pass
    return {
        "duration": round(total, 2),
        "duration_bucket": _bucket_duration(total),
        "segments": len(segs),
        "segments_bucket": _bucket_segments(len(segs)),
        "has_hook_role": "hook" in roles[:1],
        "first_role": roles[0] if roles else "",
        "captions_preset": preset,
        "sfx_events": n_sfx,
        "avg_speed": round(sum(speeds) / len(speeds), 2) if speeds else 1.0,
    }


def _dataset(home) -> list[dict]:
    """Runs with at least one views metric, with features and optional retention summary."""
    metrics = ledger.all_metrics(home)
    by_run: dict[str, dict] = {}
    ret_by_run: dict[str, dict] = {}
    for m in metrics:
        if m.get("retention"):
            try:
                curve = json.loads(m["retention"]) if isinstance(m["retention"], str) else m["retention"]
            except Exception:
                curve = None
            summ = summarize_retention(curve) if curve else None
            if summ:
                ret_by_run[m["run_id"]] = summ
        if m.get("views") is None:
            continue
        cur = by_run.get(m["run_id"])
        if cur is None or (m.get("fetched_at") or "") >= (cur.get("fetched_at") or ""):
            by_run[m["run_id"]] = m
    rows = []
    for run_id, m in by_run.items():
        run = ledger.get_run(home, run_id)
        if not run:
            continue
        edit_path = Path(home) / "runs" / run_id / "edit.json"
        if not edit_path.exists():
            continue
        try:
            edit = read_json(edit_path)
        except Exception:
            continue
        feats = features_from_edit(home, edit)
        feats["run"] = run_id
        feats["views"] = m["views"]
        feats["log_views"] = math.log(max(1, int(m["views"])) + 1)
        feats["retention"] = ret_by_run.get(run_id)
        rows.append(feats)
    return rows


def report(home) -> dict:
    rows = _dataset(home)
    if not rows:
        return {"n": 0, "note": "no runs with views yet: `clipper mark <run> posted ...` then `clipper pull youtube ...` or `clipper pull csv ...`"}
    groups: dict[str, dict] = {}

    def add_group(key: str, bucket: str, r: dict):
        g = groups.setdefault(key, {}).setdefault(bucket, {"n": 0, "views": [], "sum_log": 0.0, "rets": []})
        g["n"] += 1
        g["views"].append(r["views"])
        g["sum_log"] += r["log_views"]
        if r.get("retention"):
            g["rets"].append(r["retention"]["avg"])

    for r in rows:
        add_group("duration_bucket", r["duration_bucket"], r)
        add_group("segments_bucket", r["segments_bucket"], r)
        add_group("captions_preset", r["captions_preset"], r)
        add_group("first_role_is_hook", "hook" if r["has_hook_role"] else "other", r)
    summary = {}
    for k, buckets in groups.items():
        summary[k] = {}
        for b, v in buckets.items():
            summary[k][b] = {
                "n": v["n"],
                "mean_views": round(sum(v["views"]) / v["n"], 1),
                "mean_log": round(v["sum_log"] / v["n"], 3),
                "mean_retention": round(sum(v["rets"]) / len(v["rets"]), 4) if v["rets"] else None,
            }
    with_ret = [r for r in rows if r.get("retention")]
    return {
        "n": len(rows),
        "retention_n": len(with_ret),
        "rows": rows,
        "groups": summary,
    }


def fit(home, k_shrink: float = 2.0) -> dict:
    rep = report(home)
    rows = rep.get("rows") or []
    if not rows:
        return {"fitted": False, "note": rep.get("note")}
    global_mean = sum(r["log_views"] for r in rows) / len(rows)
    groups = rep["groups"]
    weights: dict[str, dict] = {}
    ret_weights: dict[str, dict] = {}
    ret_rows = [r for r in rows if r.get("retention")]
    for key, buckets in groups.items():
        weights[key] = {}
        ret_weights[key] = {}
        for b, v in buckets.items():
            shrunk = (v["mean_log"] * v["n"] + global_mean * k_shrink) / (v["n"] + k_shrink)
            weights[key][b] = {"n": v["n"], "lift": round(shrunk - global_mean, 4)}
    retention = None
    if ret_rows:
        g_ret = sum(r["retention"]["avg"] for r in ret_rows) / len(ret_rows)
        for key, buckets in groups.items():
            for b, v in buckets.items():
                if not v.get("rets"):
                    continue
                m = sum(v["rets"]) / len(v["rets"])
                shr = (m * len(v["rets"]) + g_ret * k_shrink) / (len(v["rets"]) + k_shrink)
                ret_weights[key][b] = {"n": len(v["rets"]), "lift": round(shr - g_ret, 4)}
        ret_weights = {k: t for k, t in ret_weights.items() if t}
        retention = {"n": len(ret_rows), "global_mean": round(g_ret, 4), "weights": ret_weights}
    doc = {
        "fitted": True,
        "fitted_at": now_iso(),
        "n": len(rows),
        "global_log_mean": round(global_mean, 4),
        "weights": weights,
        "retention": retention,
    }
    write_json(Path(home) / "scorer.json", doc)
    return doc


def _heuristic(feats: dict) -> tuple[float, list[str]]:
    s = 0.0
    reasons = []
    d = feats.get("duration", 0.0)
    if 18 <= d <= 60:
        s += 30
        reasons.append("duration in 18-60s (+30)")
    elif 10 <= d <= 90:
        s += 15
        reasons.append("duration in 10-90s (+15)")
    if feats.get("has_hook_role"):
        s += 15
        reasons.append("first segment is a hook (+15)")
    if feats.get("segments", 0) >= 2:
        s += 15
        reasons.append("2+ segments (+15)")
    if feats.get("captions_preset", "off") != "off":
        s += 10
        reasons.append("captions on (+10)")
    if feats.get("sfx_events", 0) >= 1:
        s += 5
        reasons.append("has sfx (+5)")
    if 3 <= (d / max(1, feats.get("segments", 1))) <= 12:
        s += 10
        reasons.append("avg segment 3-12s (+10)")
    return round(min(100.0, s), 1), reasons


def score_features(home, feats: dict) -> dict:
    scorer_path = Path(home) / "scorer.json"
    if scorer_path.exists():
        try:
            sc = read_json(scorer_path)
        except Exception:
            sc = {}
        if sc.get("fitted"):
            g = float(sc.get("global_log_mean", 0.0))
            total = g
            factors = []
            buckets = {
                "duration_bucket": feats.get("duration_bucket"),
                "segments_bucket": feats.get("segments_bucket"),
                "captions_preset": feats.get("captions_preset"),
                "first_role_is_hook": "hook" if feats.get("has_hook_role") else "other",
            }
            for key, table in sc.get("weights", {}).items():
                bucket = buckets.get(key)
                if bucket in table:
                    lift = table[bucket]["lift"]
                    total += lift
                    factors.append(f"{key}={bucket}: {lift:+.3f}")
            out = {"score": round(max(1.0, math.exp(total) - 1), 0), "kind": "learned", "model": "log-views linear", "factors": factors, "n": sc.get("n")}
            ret = sc.get("retention")
            if ret:
                total_r = float(ret.get("global_mean", 0.0))
                for key, table in ret.get("weights", {}).items():
                    bucket = buckets.get(key)
                    if bucket in table:
                        total_r += table[bucket]["lift"]
                out["retention_forecast"] = round(total_r, 4)
            return out
    h, reasons = _heuristic(feats)
    return {"score": h, "kind": "heuristic", "max": 100, "factors": reasons}


def score_edit(home, edit: dict) -> dict:
    feats = features_from_edit(home, edit)
    res = score_features(home, feats)
    res["features"] = feats
    return res
