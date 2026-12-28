"""End-to-end CLI test on a synthetic sample.

Needs ffmpeg + ffprobe; skipped otherwise. Runs in-process through clipper.cli.main().
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from clipper import cli


def run(args, expect=0, capsys=None):
    rc = cli.main([str(a) for a in args])
    out = capsys.readouterr() if capsys else None
    if expect is not None:
        assert rc == expect, f"args={args} rc={rc} out={(out.out if out else '')[-800:]} err={(out.err if out else '')[-800:]}"
    return rc, (out.out if out else ""), (out.err if out else "")


def jrun(args, capsys, expect=0):
    rc, out, _err = run(args, expect=expect, capsys=capsys)
    return json.loads(out) if out.strip().startswith(("{", "[")) else {"_rc": rc, "_out": out}


def test_full_pipeline(sample, tmp_path, capsys):
    home = tmp_path / "home"
    base = ["--home", home, "--json"]
    src_mp4 = sample / "sample.mp4"
    words = sample / "sample.words.json"

    # doctor
    doc = jrun(base + ["doctor"], capsys)
    assert doc["ok"] is True

    # ingest + duplicate detection
    rec = jrun(base + ["ingest", src_mp4, "--name", "sample"], capsys)
    sid = rec["id"]
    assert sid.startswith("src-")
    rec2 = jrun(base + ["ingest", src_mp4, "--name", "sample"], capsys)
    assert rec2["id"] == sid and rec2.get("already") is True

    # index with a word-level transcript
    idx = jrun(base + ["index", sid, "--transcript", words], capsys)
    assert idx["units"] == 4
    assert idx["speech_segments"] >= 3
    units = json.loads((home / "sources" / sid / "units.json").read_text(encoding="utf-8"))
    assert units["has_word_times"] is True
    assert [u["id"] for u in units["units"]] == ["u001", "u002", "u003", "u004"]
    assert (home / "sources" / sid / "transcript.md").exists()

    # brief (text mode)
    rc, out, _err = run(["--home", home, "brief", sid], expect=0, capsys=capsys)
    assert "u001" in out and "Hook suggestions" in out

    # new run
    created = jrun(base + ["new", sid, "--name", "money-skill", "--idea", "you need a skill someone pays for, not money"], capsys)
    run_id = created["run"]
    edit_path = home / "runs" / run_id / "edit.json"
    assert edit_path.exists()

    # edit: 4 segments, hook first, SFX on cuts
    edit = {
        "version": 1,
        "source": sid,
        "title": "Skill beats money",
        "idea": "you need a skill someone pays for, not money",
        "format": "vertical",
        "fps": 30,
        "captions": {"enabled": True, "preset": "bold"},
        "crop": {"mode": "auto", "zoom": 1.0},
        "audio": {"target_lufs": -14.0, "true_peak": -1.0, "fade_ms": 30},
        "segments": [
            {"unit": "u001", "role": "hook", "sfx": [{"at": 0.0, "name": "whoosh", "gain_db": -10}]},
            {"unit": "u002", "role": "premise", "sfx": [{"at": 0.0, "name": "click", "gain_db": -12}]},
            {"unit": "u003", "role": "point", "sfx": [{"at": 0.0, "name": "pop", "gain_db": -10}]},
            {"unit": "u004", "role": "payoff", "sfx": [{"at": 0.0, "name": "impact", "gain_db": -10}]},
        ],
    }
    edit_path.write_text(json.dumps(edit), encoding="utf-8")

    chk = jrun(base + ["check", run_id], capsys)
    assert chk["ok"] is True
    assert chk["summary"]["segments"] == 4

    # preview render + QA
    prev = jrun(base + ["render", run_id, "--preview"], capsys)
    assert prev["mode"] == "preview"
    assert prev["beats"] == 4 and prev["cache_hits"] + prev["cache_misses"] == 4
    assert Path(prev["out"]).exists() and prev["size_bytes"] > 20_000
    qa_prev = jrun(base + ["qa", run_id], capsys)
    assert qa_prev["status"] == "pass", qa_prev

    # final render + QA
    fin = jrun(base + ["render", run_id], capsys)
    assert fin["mode"] == "final" and fin["width"] == 1080 and fin["height"] == 1920
    out_path = Path(fin["out"])
    assert out_path.exists() and out_path.stat().st_size > 100_000
    # a second final render reuses all four cached beat masters
    fin2 = jrun(base + ["render", run_id], capsys)
    assert fin2["cache_hits"] == 4 and fin2["cache_misses"] == 0
    qa = jrun(base + ["qa", run_id], capsys)
    assert qa["status"] == "pass", qa
    names = {c["name"] for c in qa["checks"]}
    assert {"video_spec", "audio_spec", "duration", "loudness", "mid_word_cut", "captions"} <= names

    # duplicate-idea check via ledger
    dup = jrun(base + ["ledger", "check", "--idea", "you need a paid skill, not money"], capsys)
    assert dup["duplicate"] is True

    # score
    sc = jrun(base + ["score", run_id], capsys)
    assert sc["kind"] == "heuristic" and sc["score"] > 0

    # variants
    var = jrun(base + ["variants", run_id, "--hooks", "u002,u003"], capsys)
    assert len(var["variants"]) == 2
    v0 = var["variants"][0]["run"]
    vedit = json.loads((home / "runs" / v0 / "edit.json").read_text(encoding="utf-8"))
    assert vedit["segments"][0]["unit"] == "u002" and vedit["segments"][0]["role"] == "hook"
    assert all(s.get("unit") != "u002" for s in vedit["segments"][1:])
    # variant preview reuses the four preview beat masters from the base run
    vprev = jrun(base + ["render", v0, "--preview"], capsys)
    assert vprev["beats"] == 4 and vprev["cache_hits"] == 4 and vprev["cache_misses"] == 0
    v1 = var["variants"][1]["run"]
    vprev1 = jrun(base + ["render", v1, "--preview"], capsys)
    assert vprev1["cache_hits"] == 4
    # cold-cache batch render: two workers share beat segments (variants) -> must not race
    shutil.rmtree(home / "cache" / "beats")
    batch = jrun(base + ["batch", "render", v0, v1, "--preview", "--workers", "2"], capsys)
    assert len(batch["results"]) == 2 and all(r["ok"] for r in batch["results"]), batch
    assert all(Path(r["out"]).exists() for r in batch["results"])
    # cache is intact afterwards: a re-render is all hits
    after = jrun(base + ["render", v0, "--preview"], capsys)
    assert after["cache_hits"] == 4 and after["cache_misses"] == 0

    # ledger list + export
    rows = jrun(base + ["ledger", "list"], capsys)
    assert len(rows) == 3
    exp = jrun(base + ["ledger", "export"], capsys)
    assert Path(exp["exported"]).exists()

    # mark posted + pull csv + learn
    jrun(base + ["mark", run_id, "posted", "--platform", "tiktok", "--url", "https://tiktok.com/@x/video/1"], capsys)
    csv_path = tmp_path / "metrics.csv"
    csv_path.write_text("platform,at_hours,views,likes,comments\ntiktok,24,15000,300,20\ntiktok,72,40000,700,55\n", encoding="utf-8")
    pulled = jrun(base + ["pull", "csv", "--run", run_id, "--file", csv_path], capsys)
    assert pulled["added"] == 2
    jrun(base + ["learn", "report"], capsys)
    doc_fit = jrun(base + ["learn", "fit"], capsys)
    assert doc_fit["fitted"] is True and doc_fit["n"] == 1
    sc2 = jrun(base + ["score", run_id], capsys)
    assert sc2["kind"] == "learned"


def test_repair_mid_word_cut(sample, tmp_path, capsys):
    home = tmp_path / "home"
    base = ["--home", home, "--json"]
    rec = jrun(base + ["ingest", sample / "sample.mp4", "--name", "sample"], capsys)
    sid = rec["id"]
    jrun(base + ["index", sid, "--transcript", sample / "sample.words.json", "--no-faces", "--no-scenes"], capsys)
    created = jrun(base + ["new", sid, "--name", "broken", "--idea", "repair test"], capsys)
    run_id = created["run"]
    bad = {
        "version": 1, "source": sid, "title": "broken", "idea": "repair test",
        "captions": {"enabled": True, "preset": "clean"},
        "segments": [{"start": 1.0, "end": 7.3, "role": "hook"}, {"unit": "u003", "role": "point"}],
    }
    (home / "runs" / run_id / "edit.json").write_text(json.dumps(bad), encoding="utf-8")
    jrun(base + ["render", run_id, "--preview"], capsys)
    qa = jrun(base + ["qa", run_id], capsys, expect=1)
    assert qa["status"] == "fail"
    failed = [c for c in qa["checks"] if not c["ok"] and c["severity"] == "fail"]
    assert [c["name"] for c in failed] == ["mid_word_cut"]
    fixed = jrun(base + ["repair", run_id], capsys)
    assert fixed["status"] == "pass" and fixed["attempts"] >= 1
    assert any("people" in a for h in fixed["history"] for a in h["applied"])
    assert (home / "runs" / run_id / "edit.original.json").exists()
    # edit.json now has an explicit snapped start before the "people" word
    new_edit = json.loads((home / "runs" / run_id / "edit.json").read_text(encoding="utf-8"))
    assert new_edit["segments"][0]["start"] <= 1.4
    qa2 = jrun(base + ["qa", run_id], capsys)
    assert qa2["status"] == "pass"


def test_batch_index_and_music_ducking(sample, tmp_path, capsys):
    import math
    import struct
    import wave

    home = tmp_path / "home"
    base = ["--home", home, "--json"]
    bi = jrun(base + ["batch", "index", sample / "sample.mp4"], capsys)
    assert bi["results"][0]["ok"] is True
    sid = bi["results"][0]["source"]
    jrun(base + ["index", sid, "--transcript", sample / "sample.words.json", "--no-faces", "--no-scenes"], capsys)
    created = jrun(base + ["new", sid, "--name", "music-test", "--idea", "music ducking test"], capsys)
    run_id = created["run"]
    mpath = home / "runs" / run_id / "music.wav"
    sr = 44100
    with wave.open(str(mpath), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"".join(struct.pack("<h", int(0.2 * 32767 * math.sin(2 * math.pi * 220 * i / sr))) for i in range(sr * 12)))
    edit = {
        "version": 1, "source": sid, "title": "music ducking", "idea": "music ducking test",
        "captions": {"enabled": True, "preset": "top"},
        "music": {"file": "music.wav", "gain_db": -24, "duck": True},
        "segments": [{"unit": "u001", "role": "hook"}, {"unit": "u003", "role": "payoff"}],
    }
    (home / "runs" / run_id / "edit.json").write_text(json.dumps(edit), encoding="utf-8")
    info = jrun(base + ["render", run_id, "--preview"], capsys)
    assert info["beats"] == 2
    qa = jrun(base + ["qa", run_id], capsys)
    assert qa["status"] == "pass", qa
    filt = (home / "runs" / run_id / "filter.txt").read_text(encoding="utf-8")
    assert filt.count("sidechaincompress") == 1
    assert "-stream_loop" in json.loads((home / "runs" / run_id / "filter.inputs.json").read_text(encoding="utf-8"))


def test_check_reports_errors_without_rendering(sample, tmp_path, capsys):
    home = tmp_path / "home"
    base = ["--home", home, "--json"]
    rec = jrun(base + ["ingest", sample / "sample.mp4", "--name", "sample"], capsys)
    jrun(base + ["index", rec["id"], "--transcript", sample / "sample.words.json", "--no-faces", "--no-scenes"], capsys)
    created = jrun(base + ["new", rec["id"], "--name", "invalid", "--idea", "invalid test"], capsys)
    run_id = created["run"]
    bad = {"version": 1, "source": rec["id"], "segments": [{"unit": "u404"}]}
    (home / "runs" / run_id / "edit.json").write_text(json.dumps(bad), encoding="utf-8")
    rc, out, _err = run(["--home", home, "--json", "check", run_id], expect=1, capsys=capsys)
    doc = json.loads(out)
    assert doc["ok"] is False and any("unknown unit" in e for e in doc["errors"])
