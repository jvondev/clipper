"""Unit tests that do not need ffmpeg."""

from __future__ import annotations

import json

import pytest

from clipper import ledger
from clipper.brief import format_brief, hook_candidates
from clipper.captions import build_ass, chunk_words
from clipper.edit import EditError, default_edit, find_mid_word_cuts, resolve
from clipper.learn import fit, score_features
from clipper.pull import parse_youtube_id, pull_csv, pull_retention, pull_youtube
from clipper.render import build_filter, crop_fractions
from clipper.sfx import ensure_sfx, list_sfx
from clipper.transcript import synthesize_words
from clipper.util import fmt_clock, idea_similarity, idea_tokens, parse_time, read_json, slugify, write_json

SOURCE = {"id": "src-test0001", "title": "Test", "name": "test", "path": "x.mp4", "media": {"duration": 30.0, "width": 1920, "height": 1080, "fps": 30.0, "has_audio": True}}


def units_doc():
    return {
        "version": 1,
        "source": "src-test0001",
        "has_word_times": True,
        "units": [
            {"id": "u001", "start": 1.0, "end": 4.0, "text": "Most people think you need money.", "dur": 3.0, "rms_db": -20.0, "question": False,
             "words": [{"w": "Most", "s": 1.0, "e": 1.3}, {"w": "people", "s": 1.4, "e": 1.8}, {"w": "think", "s": 1.9, "e": 2.4}, {"w": "you", "s": 2.5, "e": 2.9}, {"w": "need", "s": 3.0, "e": 3.4}, {"w": "money.", "s": 3.5, "e": 4.0}]},
            {"id": "u002", "start": 5.0, "end": 8.0, "text": "That is wrong, and here is why?", "dur": 3.0, "rms_db": -22.0, "question": True,
             "words": [{"w": "That", "s": 5.0, "e": 5.3}, {"w": "is", "s": 5.4, "e": 5.7}, {"w": "wrong,", "s": 5.8, "e": 6.4}]},
            {"id": "u003", "start": 9.0, "end": 12.0, "text": "Start with what you already know.", "dur": 3.0, "rms_db": -18.0, "question": False, "words": []},
        ],
    }


# ----------------------------------------------------------------------------- util


def test_time_helpers():
    assert parse_time("83.4") == 83.4
    assert parse_time("1:23.5") == 83.5
    assert parse_time("01:02:03.5") == 3723.5
    assert fmt_clock(83.4) == "01:23.4"
    assert fmt_clock(3723.5) == "1:02:03.5"
    assert slugify("Hello, World! 2026") == "hello-world-2026"
    assert slugify("") == "clip"


def test_idea_similarity():
    a = "you need a skill someone pays for, not money, to start earning"
    b = "you need a paid skill not money to start earning"
    c = "how to cook rice on a stove"
    assert idea_similarity(a, b) > 0.6
    assert idea_similarity(a, c) < 0.2
    assert idea_tokens("The secret to X") == frozenset({"secret"})


def test_json_roundtrip(tmp_path):
    p = tmp_path / "a" / "b.json"
    write_json(p, {"x": 1})
    assert read_json(p) == {"x": 1}


# ----------------------------------------------------------------------------- edit


def test_default_edit_resolves_units():
    raw = default_edit("src-test0001", title="T", idea="idea")
    raw["segments"] = [
        {"unit": "u001", "role": "hook", "sfx": [{"at": 0.0, "name": "whoosh", "gain_db": -10}]},
        {"unit": "u002", "role": "point", "speed": 2.0},
        {"unit": "u003", "role": "payoff"},
    ]
    res = resolve(raw, units_doc(), SOURCE)
    assert res["total"] == pytest.approx(3.0 + 1.5 + 3.0)
    assert res["segments"][1]["t_start"] == pytest.approx(3.0)
    assert res["segments"][1]["t_end"] == pytest.approx(4.5)
    # words from unit land on the timeline and are time-compressed by speed
    s2 = res["segments"][1]["words"]
    assert s2[0]["s"] == pytest.approx(3.0)
    assert s2[1]["s"] == pytest.approx(3.0 + (5.4 - 5.0) / 2.0)
    # unit without word timings gets synthesized words
    assert len(res["segments"][2]["words"]) == 6
    assert res["sfx_events"][0]["name"] == "whoosh"


def test_resolve_errors_are_collected():
    raw = default_edit("src-test0001")
    raw["segments"] = [
        {"unit": "u999"},
        {"unit": "u001", "speed": 9.0},
        {"start": 10, "end": 5},
        {"unit": "u001", "crop": {"mode": "banana"}},
    ]
    with pytest.raises(EditError) as ei:
        resolve(raw, units_doc(), SOURCE)
    text = " ".join(ei.value.errors)
    assert "unknown unit" in text
    assert "speed" in text
    assert "end must be greater than start" in text
    assert "crop.mode" in text


def test_empty_segments_is_error():
    raw = default_edit("src-test0001")
    with pytest.raises(EditError) as ei:
        resolve(raw, units_doc(), SOURCE)
    assert any("non-empty list" in e for e in ei.value.errors)


def test_mid_word_cuts_detected():
    raw = default_edit("src-test0001")
    raw["segments"] = [{"start": 1.5, "end": 4.0, "role": "hook"}]  # 1.5 is inside "people" (1.4-1.8)
    res = resolve(raw, units_doc(), SOURCE)
    hits = find_mid_word_cuts(res, units_doc())
    assert len(hits) == 1
    assert hits[0]["word"] == "people"
    assert hits[0]["side"] == "start"


def test_clean_boundaries_no_hits():
    raw = default_edit("src-test0001")
    raw["segments"] = [{"unit": "u001", "role": "hook"}, {"unit": "u002"}]
    res = resolve(raw, units_doc(), SOURCE)
    assert find_mid_word_cuts(res, units_doc()) == []


def test_speed_and_crop_validation_ranges():
    raw = default_edit("src-test0001")
    raw["crop"] = {"mode": "custom", "x": 2.0, "y": -1.0, "zoom": 1.5}
    raw["segments"] = [{"unit": "u001"}]
    res = resolve(raw, units_doc(), SOURCE)
    c = res["segments"][0]["crop"]
    assert c["x"] == 1.0 and c["y"] == 0.0 and c["zoom"] == 1.5


def test_synthesize_words():
    w = synthesize_words("one two three", 2.0, 5.0)
    assert len(w) == 3
    assert w[0]["s"] == 2.0 and w[-1]["e"] == pytest.approx(5.0)


# ----------------------------------------------------------------------------- captions


def test_chunk_words_limits():
    words = [{"w": f"w{i}", "s": i * 0.3, "e": i * 0.3 + 0.25} for i in range(10)]
    chunks = chunk_words(words, max_words=3, max_chars=18, gap_split=0.8, max_chunk_sec=3.2)
    assert all(len(c) <= 3 for c in chunks)
    assert sum(len(c) for c in chunks) == 10
    # a long pause splits
    words2 = [{"w": "a", "s": 0.0, "e": 0.2}, {"w": "b", "s": 2.0, "e": 2.2}]
    assert len(chunk_words(words2, 3, 18, 0.8, 3.2)) == 2
    # sentence end splits
    words3 = [{"w": "done.", "s": 0.0, "e": 0.3}, {"w": "next", "s": 0.4, "e": 0.6}]
    assert len(chunk_words(words3, 3, 18, 0.8, 3.2)) == 2


def _resolved_for_captions():
    raw = default_edit("src-test0001")
    raw["segments"] = [{"unit": "u001", "role": "hook"}, {"unit": "u002"}]
    return resolve(raw, units_doc(), SOURCE)


def test_build_ass_contains_events_and_highlight():
    import tempfile
    from pathlib import Path

    res = _resolved_for_captions()
    tmp = Path(tempfile.mkdtemp(prefix="ass-")) / "captions.ass"
    stats = build_ass(res, "bold", tmp, canvas_w=1080, canvas_h=1920)
    text = tmp.read_text(encoding="utf-8")
    assert stats["events"] > 0
    assert "[Events]" in text and "Dialogue:" in text
    assert "\\c&H00D4FF&" in text  # accent #FFD400 -> BGR
    assert "PlayResX: 1080" in text and "PlayResY: 1920" in text
    assert "Style: Caption,Anton,92" in text
    # all dialogue events have valid ascending times
    for line in text.splitlines():
        if line.startswith("Dialogue:"):
            parts = line.split(",", 9)
            h1, m1, s1 = parts[1].split(":")
            h2, m2, s2 = parts[2].split(":")
            t1 = int(h1) * 3600 + int(m1) * 60 + float(s1)
            t2 = int(h2) * 3600 + int(m2) * 60 + float(s2)
            assert t2 > t1
    # fallback preset name works and unknown presets fall back to bold
    stats2 = build_ass(res, "does-not-exist", tmp)
    assert stats2["preset"] == "bold"


def test_build_ass_scales_for_square_canvas():
    import tempfile
    from pathlib import Path

    res = _resolved_for_captions()
    tmp = Path(tempfile.mkdtemp(prefix="ass2-")) / "c.ass"
    build_ass(res, "bold", tmp, canvas_w=1080, canvas_h=1080)
    text = tmp.read_text(encoding="utf-8")
    assert "PlayResY: 1080" in text
    assert "Style: Caption,Anton,52" in text  # 92 * 1080/1920


# ----------------------------------------------------------------------------- sfx


def test_sfx_pack_generated(tmp_path):
    files = ensure_sfx(tmp_path)
    assert set(files) == {"whoosh", "pop", "impact", "riser", "ding", "click"}
    for p in files.values():
        assert p.exists() and p.stat().st_size > 500
    names = [r["name"] for r in list_sfx(tmp_path)]
    assert names == ["whoosh", "pop", "impact", "riser", "ding", "click"]
    # idempotent
    files2 = ensure_sfx(tmp_path)
    assert files2["pop"].stat().st_size == files["pop"].stat().st_size


# ----------------------------------------------------------------------------- brief


def test_brief_and_hook_candidates():
    src = dict(SOURCE)
    idx = {"media": SOURCE["media"], "transcript": {"language": "en"}}
    text = format_brief(units_doc(), src, idx)
    assert "u001" in text and "Hook suggestions" in text
    cands = hook_candidates(units_doc()["units"], 2)
    assert len(cands) == 2
    assert cands[0]["id"] == "u002"  # question + exclamation
    js = format_brief(units_doc(), src, idx, grep="money")
    assert "u002" not in js and "u001" in js


# ----------------------------------------------------------------------------- ledger


def test_ledger_lifecycle(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    ledger.init(h)
    ledger.upsert_source(h, {"id": "src-1", "name": "s", "title": "T", "path": "p", "sha256": "abc", "media": {"duration": 10, "width": 1920, "height": 1080, "fps": 30}})
    ledger.add_run(h, "r-1", "src-1", "one", "Title 1", "you need a skill someone pays for, not money")
    ledger.add_idea(h, "you need a skill someone pays for, not money", "r-1", "src-1")
    sims = ledger.find_similar_ideas(h, "you need a paid skill not money")
    assert sims and sims[0]["run_id"] == "r-1" and sims[0]["similarity"] >= 0.5
    assert ledger.find_similar_ideas(h, "completely unrelated cooking topic here") == []
    ledger.update_run(h, "r-1", status="rendered", meta={"units": ["u001", "u002"], "hook": "u001"})
    assert "r-1" in ledger.runs_using_unit(h, "src-1", "u001")
    ledger.mark_posted(h, "r-1", "youtube", "https://youtu.be/abc")
    assert ledger.posts_for(h, "r-1")[0]["platform"] == "youtube"
    ledger.add_metric(h, "r-1", "youtube", at_hours=24.0, views=1234, likes=10, comments=2)
    assert ledger.metrics_for(h, "r-1")[0]["views"] == 1234
    st = ledger.stats(h)
    assert st["sources"] == 1 and st["runs"] == 1 and st["posts"] == 1
    md = ledger.export_markdown(h)
    assert "r-1" in md.read_text(encoding="utf-8")


# ----------------------------------------------------------------------------- learn


def test_learn_fit_and_score(tmp_path):
    h = tmp_path / "home"
    (h / "runs" / "r-a").mkdir(parents=True)
    (h / "runs" / "r-b").mkdir(parents=True)
    ledger.init(h)
    edit_a = {"version": 1, "source": "s", "idea": "a", "captions": {"enabled": True, "preset": "bold"},
              "segments": [{"unit": "u1", "role": "hook", "start": 0, "end": 20}, {"unit": "u2", "role": "payoff", "start": 21, "end": 40}]}
    edit_b = edit_a.copy()
    write_json(h / "runs" / "r-a" / "edit.json", edit_a)
    write_json(h / "runs" / "r-b" / "edit.json", edit_b)
    ledger.add_run(h, "r-a", "s", "a", "a", "idea a")
    ledger.add_run(h, "r-b", "s", "b", "b", "idea b")
    ledger.add_metric(h, "r-a", "youtube", at_hours=24, views=1000)
    ledger.add_metric(h, "r-b", "youtube", at_hours=24, views=2000)
    doc = fit(h)
    assert doc["fitted"] and doc["n"] == 2
    assert (h / "scorer.json").exists()
    res = score_features(h, {"duration": 40, "duration_bucket": "mid_36_55s", "segments": 2, "segments_bucket": "two_three", "captions_preset": "bold", "has_hook_role": True, "sfx_events": 0})
    assert res["kind"] == "learned" and res["score"] > 0
    # heuristic fallback without a fitted scorer
    h2 = tmp_path / "home2"
    h2.mkdir()
    res2 = score_features(h2, {"duration": 30, "segments": 3, "captions_preset": "bold", "has_hook_role": True, "sfx_events": 1})
    assert res2["kind"] == "heuristic" and 0 < res2["score"] <= 100


# ----------------------------------------------------------------------------- pull


def test_parse_youtube_id():
    assert parse_youtube_id("https://www.youtube.com/shorts/abcDEF12345") == "abcDEF12345"
    assert parse_youtube_id("https://youtu.be/abcDEF12345?t=3") == "abcDEF12345"
    assert parse_youtube_id("https://www.youtube.com/watch?v=abcDEF12345") == "abcDEF12345"
    assert parse_youtube_id("not a url") is None


def test_pull_youtube_mocked(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    ledger.init(h)
    ledger.add_run(h, "r-1", "s", "n", "t", "i")
    monkeypatch.setattr("clipper.pull._http_get_json", lambda url, headers=None, timeout=30: {"items": [{"statistics": {"viewCount": "4321", "likeCount": "12", "commentCount": "3"}}]})
    res = pull_youtube(h, "r-1", url="https://youtu.be/abcDEF12345", api_key="k")
    assert res["views"] == 4321 and res["likes"] == 12 and res["comments"] == 3
    m = ledger.metrics_for(h, "r-1")[-1]
    assert m["views"] == 4321 and m["platform"] == "youtube"


def test_pull_retention_mocked(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    ledger.init(h)
    ledger.add_run(h, "r-1", "s", "n", "t", "i")
    monkeypatch.setattr("clipper.pull._http_get_json", lambda url, headers=None, timeout=30: {"rows": [[0.01, 0.9, 1.1], [0.5, 0.55, 0.8]]})
    res = pull_retention(h, "r-1", video_id="abcDEF12345", token="t")
    assert res["points"] == 2 and res["curve"][1]["watch_ratio"] == 0.55
    m = ledger.metrics_for(h, "r-1")[-1]
    assert json.loads(m["retention"])[0]["elapsed"] == 0.01


def test_pull_csv(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    ledger.init(h)
    ledger.add_run(h, "r-1", "s", "n", "t", "i")
    csv_path = tmp_path / "m.csv"
    csv_path.write_text("platform,at_hours,views,likes,comments\ntiktok,24,5000,100,9\ntiktok,72,9000,150,11\n", encoding="utf-8")
    res = pull_csv(h, "r-1", csv_path)
    assert res["added"] == 2
    ms = ledger.metrics_for(h, "r-1")
    assert [m["views"] for m in ms] == [5000, 9000]


# ----------------------------------------------------------------------------- render filter (pure)


def _resolved_for_filter():
    raw = default_edit("src-test0001")
    raw["segments"] = [
        {"unit": "u001", "role": "hook", "crop": {"zoom": 1.2}, "sfx": [{"at": 0.0, "name": "whoosh", "gain_db": -8}]},
        {"unit": "u002", "role": "point", "speed": 1.5},
    ]
    res = resolve(raw, units_doc(), SOURCE)
    res["music"] = {"file": "music.mp3", "gain_db": -20.0, "duck": True}
    return res


def test_build_filter_graph():
    res = _resolved_for_filter()
    built = build_filter(res, source_path="src.mp4", source_has_audio=True, faces=[], captions_ass="captions.ass", sfx_paths={"whoosh": "w.wav", "pop": "p.wav", "impact": "i.wav", "riser": "r.wav", "ding": "d.wav", "click": "c.wav"}, src_w=1920, src_h=1080, out_w=1080, out_h=1920, out_fps=30)
    f = built["filter"]
    assert "concat=n=2:v=1:a=1" in f
    assert "ass=filename=captions.ass:fontsdir=fonts" in f
    assert "sidechaincompress" in f
    assert "loudnorm=I=-14.0:TP=-1.0" in f
    assert "atempo=1.5000" in f
    assert "adelay=0|0" in f
    assert "-stream_loop" in built["inputs"]


def test_build_filter_input_count():
    res = _resolved_for_filter()
    built = build_filter(res, source_path="src.mp4", source_has_audio=True, faces=[], captions_ass=None, sfx_paths={"whoosh": "w.wav", "pop": "p.wav", "impact": "i.wav", "riser": "r.wav", "ding": "d.wav", "click": "c.wav"}, src_w=1920, src_h=1080, out_w=1080, out_h=1920, out_fps=30)
    # 2 segment inputs + 1 sfx input + 1 music input = 4 "-i"
    assert built["inputs"].count("-i") == 4
    assert "[vcat]null[vout]" in built["filter"]


def test_build_filter_no_audio_uses_silence():
    res = _resolved_for_filter()
    res["music"] = None
    res["sfx_events"] = []
    built = build_filter(res, source_path="src.mp4", source_has_audio=False, faces=[], captions_ass=None, sfx_paths={}, src_w=1920, src_h=1080, out_w=1080, out_h=1920, out_fps=30)
    assert "anullsrc" in " ".join(built["inputs"])
    assert "[aout]" in built["filter"]


def test_crop_fractions_face_centering():
    faces = [{"t": 2.0, "x": 0.25, "y": 0.5, "w": 0.1, "n": 1}]
    fx, fy = crop_fractions({"mode": "auto"}, 1920, 1080, 1080, 1920, faces, 1.0, 4.0)
    assert 0.0 <= fx < 0.5 and fy == 0.5
    assert crop_fractions({"mode": "custom", "x": 0.3, "y": 0.7}, 1920, 1080, 1080, 1920, faces, 1.0, 4.0) == (0.3, 0.7)
    assert crop_fractions({"mode": "center"}, 1920, 1080, 1080, 1920, faces, 1.0, 4.0) == (0.5, 0.5)
