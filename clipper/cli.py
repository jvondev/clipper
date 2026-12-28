"""clipper command line: ingest, index, brief, new, check, render, qa, repair, variants, ledger, pull, learn."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, ledger
from .acquire import find_source_id, ingest, list_sources, load_source
from .brief import format_brief
from .doctor import format_doctor, run_doctor
from .edit import EditError, default_edit, find_mid_word_cuts, plan_summary, resolve
from .ffmpeg import FFmpegError, ToolMissing
from .index import run_index
from .learn import fit as learn_fit
from .learn import report as learn_report
from .learn import score_edit
from .pull import PullError, pull_csv, pull_retention, pull_youtube, youtube_auth
from .qa import run_qa
from .render import render_run
from .repair import repair_run
from .sfx import ensure_sfx, list_sfx
from .transcript import load_units
from .util import fmt_clock, home_dir, now_iso, parse_time, read_json, slugify, write_json
from .variants import make_variants


class CliError(RuntimeError):
    pass


def _json_on(args) -> bool:
    return bool(getattr(args, "json", False))


def _out(args, obj, text: str):
    if _json_on(args):
        print(json.dumps(obj, indent=2, ensure_ascii=False))
    else:
        print(text, end="" if text.endswith("\n") else "\n")


def _quiet_log(args):
    return (lambda *a, **k: None) if _json_on(args) else print


def _source_id(home, ref: str) -> str:
    sid = find_source_id(home, ref)
    if not sid:
        raise CliError(f"unknown source: {ref!r} (try `clipper sources`)")
    return sid


def _index_doc(home, source_id: str) -> dict:
    p = Path(home) / "sources" / source_id / "index.json"
    return read_json(p) if p.exists() else {}


def _run_dir(home, ref: str) -> tuple[str, Path]:
    d = Path(home) / "runs" / ref
    if d.exists():
        return ref, d
    p = Path(ref)
    if p.exists() and p.suffix == ".json":
        return p.parent.name, p.parent
    raise CliError(f"run not found: {ref}")


def _load_edit_target(home, ref: str) -> tuple[str, Path, dict]:
    run_id, run_dir = _run_dir(home, ref)
    edit_path = Path(ref) if (Path(ref).exists() and Path(ref).suffix == ".json") else run_dir / "edit.json"
    if not edit_path.exists():
        raise CliError(f"edit.json not found for {ref}")
    return run_id, run_dir, read_json(edit_path)


# --------------------------------------------------------------------------- commands


def cmd_doctor(args) -> int:
    home = home_dir(args.home)
    doc = run_doctor(home)
    _out(args, doc, format_doctor(doc))
    return 0 if doc["ok"] else 1


def cmd_ingest(args) -> int:
    home = home_dir(args.home)
    rec = ingest(home, args.target, name=args.name, title=args.title)
    ledger.upsert_source(home, rec)
    m = rec["media"]
    text = (
        f"{'already ingested' if rec.get('already') else 'ingested'}: {rec['id']} ({rec['name']})\n"
        f"  {m['width']}x{m['height']} @ {m['fps']}fps, {fmt_clock(m['duration'])}, audio={'yes' if m['has_audio'] else 'no'}\n"
        f"  path: {rec['path']}\n"
        f"next: clipper index {rec['id']}" + (" --asr" if m["has_audio"] else "") + "\n"
    )
    _out(args, rec, text)
    return 0


def cmd_sources(args) -> int:
    home = home_dir(args.home)
    rows = []
    for s in list_sources(home):
        idx = _index_doc(home, s["id"])
        rows.append({"id": s["id"], "name": s["name"], "title": s["title"], "duration": s["media"].get("duration"), "indexed": bool(idx), "units": len((load_units(home, s["id"])).get("units", []))})
    lines = ["id                              name                 dur     indexed units  title"]
    for r in rows:
        lines.append(f"{r['id']:<31} {str(r['name'])[:20]:<20} {fmt_clock(r['duration'] or 0):<7} {str(r['indexed']):<7} {r['units']:<6} {r['title'][:40]}")
    _out(args, rows, "\n".join(lines) + "\n")
    return 0


def cmd_index(args) -> int:
    home = home_dir(args.home)
    sid = _source_id(home, args.source)
    summary = run_index(
        home,
        sid,
        asr=args.asr,
        model=args.model,
        language=args.language,
        transcript=args.transcript,
        faces=not args.no_faces,
        scenes=not args.no_scenes,
        noise_db=args.silence_db,
        silence_dur=args.silence_dur,
        log=_quiet_log(args),
    )
    ledger.upsert_source(home, load_source(home, sid), indexed=True, units=summary["units"])
    tmeta = summary.get("transcript") or {}
    text = (
        f"indexed {sid}: {summary['units']} units, {summary['speech_segments']} speech segments, {summary['scenes']} scene cuts, "
        f"faces={'yes' if summary['faces_available'] else 'no'}, transcript={tmeta.get('kind')}"
        + (f" ({tmeta.get('language')})" if tmeta.get("language") else "")
        + "\n"
        f"  transcript: {Path(home) / 'sources' / sid / 'transcript.md'}\n"
        f"next: clipper brief {sid}\n"
    )
    _out(args, summary, text)
    return 0


def cmd_brief(args) -> int:
    home = home_dir(args.home)
    sid = _source_id(home, args.source)
    source = load_source(home, sid)
    units_doc = load_units(home, sid)
    idx = _index_doc(home, sid)
    t_from = parse_time(args.from_t) if args.from_t else None
    t_to = parse_time(args.to_t) if args.to_t else None
    text = format_brief(units_doc, source, idx, grep=args.grep, start=t_from, end=t_to, limit=args.limit, show_suggestions=not args.no_suggestions)
    (Path(home) / "sources" / sid / "brief.md").write_text(text, encoding="utf-8")
    if _json_on(args):
        units = [u for u in units_doc.get("units", []) if (t_from is None or u["end"] >= t_from) and (t_to is None or u["start"] <= t_to) and (not args.grep or args.grep.lower() in u["text"].lower())]
        if args.limit:
            units = units[: args.limit]
        print(json.dumps({"source": sid, "units": units}, ensure_ascii=False))
    else:
        print(text, end="")
    return 0


def cmd_new(args) -> int:
    home = home_dir(args.home)
    sid = _source_id(home, args.source)
    source = load_source(home, sid)
    date = now_iso()[:10].replace("-", "")
    slug = slugify(args.name)
    run_id = f"r-{date}-{slug}"
    n = 2
    while (home / "runs" / run_id).exists():
        run_id = f"r-{date}-{slug}-{n}"
        n += 1
    idea = (args.idea or "").strip()
    dups = ledger.find_similar_ideas(home, idea) if idea else []
    raw = default_edit(sid, title=args.title or args.name, idea=idea)
    rdir = home / "runs" / run_id
    rdir.mkdir(parents=True, exist_ok=True)
    write_json(rdir / "edit.json", raw)
    brief_text = format_brief(load_units(home, sid), source, _index_doc(home, sid), show_suggestions=True)
    (rdir / "brief.md").write_text(brief_text, encoding="utf-8")
    ledger.add_run(home, run_id, sid, args.name, raw["title"], idea)
    if idea:
        ledger.add_idea(home, idea, run_id, sid)
    result = {
        "run": run_id,
        "dir": str(rdir),
        "edit": str(rdir / "edit.json"),
        "brief": str(rdir / "brief.md"),
        "duplicate_ideas": dups,
        "warnings": [f"similar idea already exists in {d['run_id']} (similarity {d['similarity']}): {d['text']}" for d in dups],
    }
    lines = [f"created {run_id}", f"  edit:  {rdir / 'edit.json'}", f"  brief: {rdir / 'brief.md'}"]
    for w in result["warnings"]:
        lines.append("  WARNING: " + w)
    if not idea:
        lines.append("  note: pass --idea \"one line\" so the ledger can catch duplicate ideas")
    lines.append("next: fill segments in edit.json (see brief.md / transcript.md), then `clipper check " + run_id + "`")
    _out(args, result, "\n".join(lines) + "\n")
    return 0


def cmd_check(args) -> int:
    home = home_dir(args.home)
    run_id, run_dir, raw = _load_edit_target(home, args.target)
    sid = _source_id(home, raw.get("source") or "")
    source = load_source(home, sid)
    units_doc = load_units(home, sid)
    try:
        resolved = resolve(raw, units_doc, source)
    except EditError as exc:
        if _json_on(args):
            print(json.dumps({"ok": False, "errors": exc.errors}, indent=2, ensure_ascii=False))
        else:
            print(f"INVALID {run_id}: {len(exc.errors)} error(s)")
            for e in exc.errors:
                print("  error: " + e)
        return 1

    warnings = list(resolved.get("warnings", []))
    mid = find_mid_word_cuts(resolved, units_doc)
    for m in mid:
        warnings.append(f"segment {m['segment']} {m['side']} at {m['cut']:.2f}s lands inside word '{m['word']}' ({m['word_start']:.2f}-{m['word_end']:.2f}); qa will flag it, `clipper repair` snaps it")
    if resolved["total"] < 12:
        warnings.append(f"total duration {resolved['total']:.1f}s is under 12s")
    if resolved["total"] > 90:
        warnings.append(f"total duration {resolved['total']:.1f}s is over 90s")
    first = resolved["segments"][0]
    if first.get("role") != "hook":
        warnings.append("first segment role is not 'hook' - the opening line should be the hook")
    if resolved["captions"]["enabled"] and not any(s.get("caption", True) and s.get("words") for s in resolved["segments"]):
        warnings.append("captions enabled but no segment has transcript words; captions will be empty")
    for d in ledger.find_similar_ideas(home, resolved.get("idea", ""), exclude_run=run_id):
        warnings.append(f"similar idea already used in {d['run_id']} (similarity {d['similarity']}): {d['text']}")
    hook_unit = first.get("unit")
    if hook_unit:
        used = ledger.runs_using_unit(home, sid, hook_unit, exclude_run=run_id)
        if used:
            warnings.append(f"hook unit {hook_unit} was already used by: {', '.join(used[:5])}")

    meta = {"units": [s.get("unit") for s in resolved["segments"] if s.get("unit")], "roles": [s.get("role") for s in resolved["segments"]], "hook": hook_unit, "total": resolved["total"]}
    r = ledger.get_run(home, run_id)
    if r:
        ledger.update_run(home, run_id, meta=meta)
        if resolved.get("idea") and not any(d["run_id"] == run_id for d in ledger.find_similar_ideas(home, resolved["idea"], threshold=0.99)):
            ledger.add_idea(home, resolved["idea"], run_id, sid)

    score = score_edit(home, raw)
    result = {"ok": True, "run": run_id, "summary": plan_summary(resolved), "warnings": warnings, "score": score, "mid_word_cuts": mid}
    lines = [
        f"VALID {run_id}: {resolved['total']:.2f}s, {len(resolved['segments'])} segments, {resolved['width']}x{resolved['height']}@{resolved['fps']}fps, captions={resolved['captions'].get('preset') if resolved['captions']['enabled'] else 'off'}",
        "  units: " + " ".join(f"{s.get('unit') or '-'}({s.get('role') or '?'})" for s in resolved["segments"]),
        f"  score: {score['score']} ({score['kind']})" + ((" - " + "; ".join(score.get("factors", [])[:4])) if score.get("factors") else ""),
    ]
    for w in warnings:
        lines.append("  WARN: " + w)
    if not warnings:
        lines.append("  no warnings; next: clipper render " + run_id)
    _out(args, result, "\n".join(lines) + "\n")
    return 0


def cmd_render(args) -> int:
    home = home_dir(args.home)
    run_id, run_dir = _run_dir(home, args.run)
    info = render_run(home, run_dir, preview=args.preview, out=args.out, threads=args.threads, use_cache=not getattr(args, "no_cache", False), log=_quiet_log(args))
    resolved = read_json(run_dir / "edit.resolved.json")
    meta = {"units": [s.get("unit") for s in resolved["segments"] if s.get("unit")], "roles": [s.get("role") for s in resolved["segments"]], "hook": resolved["segments"][0].get("unit"), "total": resolved["total"]}
    if ledger.get_run(home, run_id):
        ledger.update_run(home, run_id, status="rendered", output=info["out"], meta=meta)
    text = f"rendered {run_id} ({info['mode']}): {info['width']}x{info['height']}@{info['fps']}fps, {info['total']:.1f}s, {info['seconds']}s wall, {info['size_bytes'] / 1e6:.1f} MB, beats cached {info.get('cache_hits', 0)}/{info.get('beats', 0)}\n  out: {info['out']}\nnext: clipper qa {run_id}\n"
    _out(args, info, text)
    return 0


def cmd_qa(args) -> int:
    home = home_dir(args.home)
    run_id, run_dir = _run_dir(home, args.run)
    report = run_qa(home, run_id, log=_quiet_log(args))
    if ledger.get_run(home, run_id):
        ledger.update_run(home, run_id, qa_status=report["status"], status=("qa_pass" if report["status"] == "pass" else "qa_fail"))
    lines = [f"QA {report['status'].upper()} {run_id} ({len(report['checks'])} checks)"]
    for c in report["checks"]:
        if c["ok"]:
            continue
        lines.append(f"  {'FAIL' if c['severity'] == 'fail' else 'note'} {c['name']}: {c['detail']}")
    for c in report["checks"]:
        if c["ok"]:
            lines.append(f"  ok   {c['name']}: {c['detail']}")
    if report["status"] != "pass":
        lines.append(f"next: clipper repair {run_id}")
    _out(args, report, "\n".join(lines) + "\n")
    return 0 if report["status"] == "pass" else 1


def cmd_repair(args) -> int:
    home = home_dir(args.home)
    run_id, _run_dir_path = _run_dir(home, args.run)
    res = repair_run(home, run_id, max_attempts=args.max_attempts, log=_quiet_log(args))
    qa = read_json(Path(_run_dir_path) / "qa.json") if (Path(_run_dir_path) / "qa.json").exists() else {}
    if ledger.get_run(home, run_id):
        ledger.update_run(home, run_id, qa_status=qa.get("status"), status=("qa_pass" if qa.get("status") == "pass" else "qa_fail"))
    lines = [f"repair {run_id}: status={res.get('status')} attempts={res.get('attempts')}"]
    for h in res.get("history", []):
        lines.append(f"  attempt {h['attempt']}: " + "; ".join(h["applied"]))
    if res.get("failed"):
        lines.append("  still failing: " + ", ".join(res["failed"]))
    _out(args, res, "\n".join(lines) + "\n")
    return 0 if res.get("status") == "pass" else 1


def cmd_variants(args) -> int:
    home = home_dir(args.home)
    run_id, _ = _run_dir(home, args.run)
    hooks = [h.strip() for h in str(args.hooks).split(",") if h.strip()]
    if not hooks:
        raise CliError("--hooks needs at least one unit id (comma separated)")
    created = make_variants(home, run_id, hooks, max_variants=args.max, log=_quiet_log(args))
    lines = [f"variants of {run_id}: {len(created)} created"]
    for c in created:
        lines.append(f"  {c['run']}  hook {c['hook']}: {c['text']}")
    if created:
        lines.append("next: clipper render " + created[0]["run"])
    _out(args, {"run": run_id, "variants": created}, "\n".join(lines) + "\n")
    return 0


def cmd_score(args) -> int:
    home = home_dir(args.home)
    _run_id, _run_dir_path, raw = _load_edit_target(home, args.target)
    res = score_edit(home, raw)
    lines = [f"score {res['score']} ({res['kind']})" + (f" of {res.get('max')}" if res.get("max") else "")]
    for f in res.get("factors", []):
        lines.append("  - " + f)
    f = res.get("features") or {}
    lines.append(f"  features: dur={f.get('duration')}s segs={f.get('segments')} preset={f.get('captions_preset')} hook_role={f.get('has_hook_role')} sfx={f.get('sfx_events')}")
    _out(args, res, "\n".join(lines) + "\n")
    return 0


def cmd_ledger(args) -> int:
    home = home_dir(args.home)
    sub = args.ledger_cmd
    if sub == "stats":
        st = ledger.stats(home)
        _out(args, st, json.dumps(st, indent=2) + "\n")
        return 0
    if sub == "list":
        rows = ledger.list_runs(home, source=args.source, status=args.status)
        lines = ["run                                           status     qa       source      idea"]
        for r in rows:
            idea = (r.get("idea") or "").replace("\n", " ")[:70]
            lines.append(f"{r['id']:<45} {str(r.get('status') or ''):<10} {str(r.get('qa_status') or ''):<8} {str(r.get('source_id') or ''):<11} {idea}")
        _out(args, rows, "\n".join(lines) + "\n")
        return 0
    if sub == "show":
        run = ledger.get_run(home, args.run)
        if not run:
            raise CliError(f"run not found in ledger: {args.run}")
        doc = {"run": run, "posts": ledger.posts_for(home, args.run), "metrics": ledger.metrics_for(home, args.run)}
        lines = [json.dumps(run, indent=2)]
        for m in doc["metrics"]:
            lines.append(f"metric: {m['platform']} at_hours={m['at_hours']} views={m['views']} likes={m['likes']} comments={m['comments']} retention={'yes' if m.get('retention') else 'no'} fetched={m['fetched_at']}")
        for p in doc["posts"]:
            lines.append(f"post: {p['platform']} {p['url']} {p['posted_at']}")
        _out(args, doc, "\n".join(lines) + "\n")
        return 0
    if sub == "check":
        matches = ledger.find_similar_ideas(home, args.idea)
        doc = {"idea": args.idea, "matches": matches, "duplicate": bool(matches)}
        lines = ["duplicate idea risk: YES" if matches else "no similar idea found in ledger"]
        for m in matches:
            lines.append(f"  {m['run_id']} sim={m['similarity']}: {m['text']}")
        _out(args, doc, "\n".join(lines) + "\n")
        return 0
    if sub == "export":
        out = ledger.export_markdown(home, args.out)
        doc = {"exported": str(out)}
        _out(args, doc, f"exported ledger to {out}\n")
        return 0
    raise CliError("unknown ledger subcommand")


def cmd_mark(args) -> int:
    home = home_dir(args.home)
    if not ledger.get_run(home, args.run):
        raise CliError(f"run not found in ledger: {args.run}")
    ledger.mark_posted(home, args.run, args.platform, args.url, posted_at=args.at)
    doc = {"run": args.run, "platform": args.platform, "url": args.url}
    _out(args, doc, f"marked {args.run} posted on {args.platform}: {args.url}\n")
    return 0


def cmd_pull(args) -> int:
    home = home_dir(args.home)
    sub = args.pull_cmd
    if sub == "auth":
        res = youtube_auth(home, args.client_id, args.client_secret, log=(lambda *a, **k: None) if _json_on(args) else print)
        _out(args, res, f"YouTube OAuth token saved to {res['token_file']} (refresh token: {'yes' if res['has_refresh_token'] else 'no'})\n")
        return 0
    if sub == "youtube":
        res = pull_youtube(home, args.run, url=args.url, video_id=args.video_id, api_key=args.api_key)
        text = f"pulled {res['run']}: {res['views']} views, {res['likes']} likes, {res['comments']} comments (at_hours={res['at_hours']})\n"
    elif sub == "retention":
        res = pull_retention(home, args.run, video_id=args.video_id, token=args.token, start_date=args.start, end_date=args.end)
        text = f"pulled retention for {res['run']} ({res['video_id']}): {res['points']} points\n"
    elif sub == "csv":
        res = pull_csv(home, args.run, args.file)
        text = f"imported {res['added']} metric rows for {res['run']}" + (f"; skipped {len(res['skipped'])}" if res["skipped"] else "") + "\n"
    else:
        raise CliError("unknown pull subcommand")
    _out(args, res, text)
    return 0


def cmd_learn(args) -> int:
    home = home_dir(args.home)
    sub = args.learn_cmd
    if sub == "report":
        rep = learn_report(home)
        if _json_on(args):
            print(json.dumps(rep, indent=2, ensure_ascii=False))
            return 0
        if not rep.get("n"):
            print(rep.get("note", "no data"))
            return 0
        lines = [f"clips with views: {rep['n']}"]
        for key, buckets in rep["groups"].items():
            lines.append(f"- {key}:")
            for b, v in buckets.items():
                lines.append(f"    {b}: n={v['n']} mean_views={v['mean_views']}")
        print("\n".join(lines))
        return 0
    if sub == "fit":
        doc = learn_fit(home)
        if _json_on(args):
            print(json.dumps(doc, indent=2))
        elif not doc.get("fitted"):
            print(doc.get("note", "no data to fit"))
        else:
            lines = [f"fitted on {doc['n']} clips; global log-views mean {doc['global_log_mean']}"]
            for key, table in doc["weights"].items():
                lines.append(f"- {key}: " + ", ".join(f"{b} {v['lift']:+.3f} (n={v['n']})" for b, v in table.items()))
            lines.append(f"saved: {Path(home) / 'scorer.json'}")
            print("\n".join(lines))
        return 0
    raise CliError("unknown learn subcommand")


def cmd_sfx(args) -> int:
    home = home_dir(args.home)
    ensure_sfx(Path(home) / "sfx")
    rows = list_sfx(Path(home) / "sfx")
    lines = [f"{r['name']}: {r['path']}" for r in rows]
    _out(args, rows, "\n".join(lines) + "\n")
    return 0


def cmd_batch(args) -> int:
    home = home_dir(args.home)
    sub = args.batch_cmd
    if sub == "index":
        results = []
        for target in args.targets:
            try:
                rec = ingest(home, target)
                sid = rec["id"]
                ledger.upsert_source(home, rec)
                summary = run_index(
                    home, sid, asr=args.asr, model=args.model, language=args.language, transcript=None,
                    faces=not args.no_faces, scenes=not args.no_scenes, log=lambda *a, **k: None,
                )
                ledger.upsert_source(home, load_source(home, sid), indexed=True, units=summary["units"])
                results.append({"target": target, "ok": True, "source": sid, "units": summary["units"], "already": bool(rec.get("already"))})
            except Exception as exc:  # collect per-target failures, keep going
                results.append({"target": target, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:400]})
        ok = all(r["ok"] for r in results)
        lines = [f"batch index: {sum(1 for r in results if r['ok'])}/{len(results)} ok"]
        for r in results:
            lines.append(f"  {'ok ' if r['ok'] else 'ERR'} {r['target']} -> " + (f"{r['source']} ({r['units']} units)" if r["ok"] else r["error"]))
        _out(args, {"results": results}, "\n".join(lines) + "\n")
        return 0 if ok else 1
    if sub == "render":
        from concurrent.futures import ThreadPoolExecutor

        workers = max(1, min(int(args.workers or 1), 4))

        def one(run_id: str) -> dict:
            try:
                _, rd = _run_dir(home, run_id)
                info = render_run(home, rd, preview=args.preview, threads=args.threads, log=lambda *a, **k: None)
                resolved = read_json(rd / "edit.resolved.json")
                meta = {"units": [s.get("unit") for s in resolved["segments"] if s.get("unit")], "roles": [s.get("role") for s in resolved["segments"]], "hook": resolved["segments"][0].get("unit"), "total": resolved["total"]}
                if ledger.get_run(home, run_id):
                    ledger.update_run(home, run_id, status="rendered", output=info["out"], meta=meta)
                return {"run": run_id, "ok": True, "out": info["out"], "seconds": info["seconds"], "cache_hits": info.get("cache_hits"), "beats": info.get("beats")}
            except Exception as exc:
                return {"run": run_id, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:400]}

        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(one, args.runs))
        ok = all(r["ok"] for r in results)
        lines = [f"batch render: {sum(1 for r in results if r['ok'])}/{len(results)} ok (workers={workers})"]
        for r in results:
            if r["ok"]:
                lines.append(f"  ok  {r['run']}: {r['seconds']}s, cache {r['cache_hits']}/{r['beats']} -> {r['out']}")
            else:
                lines.append(f"  ERR {r['run']}: {r['error']}")
        _out(args, {"results": results, "workers": workers}, "\n".join(lines) + "\n")
        return 0 if ok else 1
    raise CliError("unknown batch subcommand")


def cmd_mcp(args) -> int:
    from .mcp import serve

    return serve(home_dir(args.home))


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--home", default=argparse.SUPPRESS, help="state directory (default ./.clipper or $CLIPPER_HOME)")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="machine-readable JSON output")

    p = argparse.ArgumentParser(prog="clipper", description="Local, agent-driven video clipping pipeline.")
    p.add_argument("--home", default=None)
    p.add_argument("--json", action="store_true", default=False)
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, **kw):
        return sub.add_parser(name, parents=[common], **kw)

    s = add("doctor", help="check ffmpeg, fonts, RAM, optional deps")
    s.set_defaults(func=cmd_doctor)

    s = add("ingest", help="register a local video file or URL as a source")
    s.add_argument("target")
    s.add_argument("--name")
    s.add_argument("--title")
    s.set_defaults(func=cmd_ingest)

    s = add("sources", help="list sources")
    s.set_defaults(func=cmd_sources)

    s = add("index", help="index a source: speech, loudness, scenes, faces, transcript units")
    s.add_argument("source")
    s.add_argument("--asr", action="store_true", help="transcribe locally with faster-whisper (optional dependency)")
    s.add_argument("--model", default="base", help="whisper model for --asr (tiny, base, small, medium, large-v3-turbo)")
    s.add_argument("--language", default=None, help="language code for --asr (default: auto)")
    s.add_argument("--transcript", default=None, help="use an existing .srt / .vtt / .json transcript instead of ASR")
    s.add_argument("--no-faces", action="store_true", help="skip face position scan")
    s.add_argument("--no-scenes", action="store_true", help="skip scene cut scan")
    s.add_argument("--silence-db", type=float, default=-35.0)
    s.add_argument("--silence-dur", type=float, default=0.35)
    s.set_defaults(func=cmd_index)

    s = add("brief", help="print the compact transcript brief + hook suggestions for an indexed source")
    s.add_argument("source")
    s.add_argument("--grep", default=None)
    s.add_argument("--from", dest="from_t", default=None)
    s.add_argument("--to", dest="to_t", default=None)
    s.add_argument("--limit", type=int, default=None)
    s.add_argument("--no-suggestions", action="store_true")
    s.set_defaults(func=cmd_brief)

    s = add("new", help="create a run (edit.json + brief.md) for a source")
    s.add_argument("source")
    s.add_argument("--name", required=True)
    s.add_argument("--idea", default="")
    s.add_argument("--title", default="")
    s.set_defaults(func=cmd_new)

    s = add("check", help="validate edit.json and print warnings/score")
    s.add_argument("target", help="run id or path to an edit.json")
    s.set_defaults(func=cmd_check)

    s = add("render", help="render a run to mp4")
    s.add_argument("run")
    s.add_argument("--preview", action="store_true", help="half-size fast preview")
    s.add_argument("--out", default=None)
    s.add_argument("--threads", type=int, default=None)
    s.add_argument("--no-cache", action="store_true", help="ignore cached beat masters and re-render them")
    s.set_defaults(func=cmd_render)

    s = add("qa", help="run deterministic QA checks on the rendered clip")
    s.add_argument("run")
    s.set_defaults(func=cmd_qa)

    s = add("repair", help="auto-fix repairable QA failures, re-render and re-check")
    s.add_argument("run")
    s.add_argument("--max-attempts", type=int, default=2)
    s.set_defaults(func=cmd_repair)

    s = add("variants", help="create variant runs with different hook units")
    s.add_argument("run")
    s.add_argument("--hooks", required=True, help="comma separated unit ids")
    s.add_argument("--max", type=int, default=6)
    s.set_defaults(func=cmd_variants)

    s = add("score", help="heuristic or learned score for an edit")
    s.add_argument("target")
    s.set_defaults(func=cmd_score)

    s = add("ledger", help="ledger: list runs, show a run, check an idea for duplicates, stats, export")
    lsub = s.add_subparsers(dest="ledger_cmd", required=True)
    ls = lsub.add_parser("list", parents=[common])
    ls.add_argument("--source", default=None)
    ls.add_argument("--status", default=None)
    ls.set_defaults(func=cmd_ledger)
    ls = lsub.add_parser("show", parents=[common])
    ls.add_argument("run")
    ls.set_defaults(func=cmd_ledger)
    ls = lsub.add_parser("check", parents=[common])
    ls.add_argument("--idea", required=True)
    ls.set_defaults(func=cmd_ledger)
    ls = lsub.add_parser("stats", parents=[common])
    ls.set_defaults(func=cmd_ledger)
    ls = lsub.add_parser("export", parents=[common])
    ls.add_argument("--out", default=None)
    ls.set_defaults(func=cmd_ledger)

    s = add("mark", help="mark a run posted (platform, url)")
    s.add_argument("run")
    s.add_argument("state", choices=["posted"])
    s.add_argument("--platform", required=True)
    s.add_argument("--url", required=True)
    s.add_argument("--at", default=None, help="ISO time (default now)")
    s.set_defaults(func=cmd_mark)

    s = add("pull", help="pull performance data into the ledger")
    psub = s.add_subparsers(dest="pull_cmd", required=True)
    ps = psub.add_parser("youtube", parents=[common])
    ps.add_argument("--run", required=True)
    ps.add_argument("--url", default=None)
    ps.add_argument("--video-id", default=None)
    ps.add_argument("--api-key", default=None)
    ps.set_defaults(func=cmd_pull)
    ps = psub.add_parser("retention", parents=[common])
    ps.add_argument("--run", required=True)
    ps.add_argument("--video-id", required=True)
    ps.add_argument("--token", default=None)
    ps.add_argument("--start", default=None)
    ps.add_argument("--end", default=None)
    ps.set_defaults(func=cmd_pull)
    ps = psub.add_parser("csv", parents=[common])
    ps.add_argument("--run", required=True)
    ps.add_argument("--file", required=True)
    ps.set_defaults(func=cmd_pull)
    ps = psub.add_parser("auth", parents=[common])
    ps.add_argument("--client-id", required=True)
    ps.add_argument("--client-secret", default=None)
    ps.set_defaults(func=cmd_pull)

    s = add("learn", help="report/fit on collected metrics")
    lsub2 = s.add_subparsers(dest="learn_cmd", required=True)
    ls = lsub2.add_parser("report", parents=[common])
    ls.set_defaults(func=cmd_learn)
    ls = lsub2.add_parser("fit", parents=[common])
    ls.set_defaults(func=cmd_learn)

    s = add("sfx", help="ensure/list the generated sound effects")
    ssub = s.add_subparsers(dest="sfx_cmd", required=True)
    for name in ("list", "ensure"):
        ss = ssub.add_parser(name, parents=[common])
        ss.set_defaults(func=cmd_sfx)

    s = add("mcp", help="run the MCP (Model Context Protocol) stdio server so agents can call clipper as tools")
    s.set_defaults(func=cmd_mcp)

    s = add("batch", help="process several sources/runs: batch index | batch render")
    bsub = s.add_subparsers(dest="batch_cmd", required=True)
    bs = bsub.add_parser("index", parents=[common])
    bs.add_argument("targets", nargs="+")
    bs.add_argument("--asr", action="store_true")
    bs.add_argument("--model", default="base")
    bs.add_argument("--language", default=None)
    bs.add_argument("--no-faces", action="store_true")
    bs.add_argument("--no-scenes", action="store_true")
    bs.set_defaults(func=cmd_batch)
    bs = bsub.add_parser("render", parents=[common])
    bs.add_argument("runs", nargs="+")
    bs.add_argument("--workers", type=int, default=1)
    bs.add_argument("--preview", action="store_true")
    bs.add_argument("--threads", type=int, default=None)
    bs.set_defaults(func=cmd_batch)

    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except EditError as exc:
        if _json_on(args):
            print(json.dumps({"error": "invalid edit", "details": exc.errors}, indent=2, ensure_ascii=False))
        else:
            print(f"error: invalid edit ({len(exc.errors)} problem(s))", file=sys.stderr)
            for e in exc.errors:
                print("  - " + e, file=sys.stderr)
        return 2
    except FFmpegError as exc:
        if _json_on(args):
            print(json.dumps({"error": str(exc), "stderr": exc.stderr}, indent=2))
        else:
            print(f"error: {exc}", file=sys.stderr)
            if exc.stderr:
                print(exc.stderr, file=sys.stderr)
        return 2
    except (CliError, ToolMissing, PullError, FileNotFoundError, KeyError, ValueError, RuntimeError) as exc:
        if _json_on(args):
            print(json.dumps({"error": str(exc)}, indent=2, ensure_ascii=False))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
