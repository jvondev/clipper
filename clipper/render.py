"""FFmpeg render: resolve edit.json, render or reuse cached beat masters, then assemble.

Two steps so variants are cheap:
1. Beat master per segment (crop, scale, speed, fades) cached in cache/beats/<key>.mp4.
2. Assembly: concat beats, burn captions, mix SFX + music (ducking), loudness master.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

from .acquire import load_source
from .captions import build_ass
from .edit import resolve
from .ffmpeg import FFmpegError, find_tool, run_capture
from .sfx import ensure_sfx
from .transcript import load_units
from .util import clamp, now_iso, package_data, read_json, write_json
from .util import sfx_dir as home_sfx_dir

BEAT_VERSION = 1

# In-process locks keyed by beat cache key: two batch workers never encode the same beat twice.
_BEAT_LOCKS: dict[str, threading.Lock] = {}
_BEAT_LOCKS_GUARD = threading.Lock()


def _beat_lock(key: str) -> threading.Lock:
    with _BEAT_LOCKS_GUARD:
        lock = _BEAT_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _BEAT_LOCKS[key] = lock
        return lock


def crop_fractions(crop: dict, src_w: int, src_h: int, out_w: int, out_h: int, faces, src_start: float, src_end: float) -> tuple[float, float]:
    """Where the crop window sits inside the slack (0..1 on each axis)."""
    mode = crop.get("mode", "auto")
    fx, fy = 0.5, 0.5
    if mode == "custom":
        return float(crop.get("x", 0.5)), float(crop.get("y", 0.5))
    if mode == "left":
        return 0.15, 0.5
    if mode == "right":
        return 0.85, 0.5
    if mode == "center":
        return 0.5, 0.5
    # auto / face: centre the crop on the median face inside the segment when known
    if faces and src_w > 0 and src_h > 0:
        xs = [float(f["x"]) for f in faces if f.get("x") is not None and (src_start - 1.0) <= float(f.get("t", -1)) <= (src_end + 1.0)]
        if xs:
            xs.sort()
            face_x = xs[len(xs) // 2]
            src_ar = src_w / src_h
            out_ar = out_w / out_h
            if src_ar > out_ar:
                scaled_w = out_h * src_ar
                slack = scaled_w - out_w
                if slack > 1e-6:
                    left = face_x * scaled_w - out_w / 2.0
                    fx = clamp(left / slack, 0.0, 1.0)
    return fx, fy


def copy_fonts(run_dir) -> None:
    dst = Path(run_dir) / "fonts"
    dst.mkdir(parents=True, exist_ok=True)
    for f in sorted((package_data() / "fonts").glob("*.ttf")):
        target = dst / f.name
        if not target.exists() or target.stat().st_size != f.stat().st_size:
            shutil.copy(f, target)


def _even(n: float) -> int:
    v = int(round(n))
    return v - (v % 2)


def beat_key(source_sha: str, seg: dict, fx: float, fy: float, out_w: int, out_h: int, out_fps: int, fade_ms: float) -> str:
    """Content address for one beat master. Any change in crop/speed/size/fades/fades -> new key."""
    payload = {
        "v": BEAT_VERSION,
        "sha": source_sha,
        "start": seg["src_start"],
        "end": seg["src_end"],
        "speed": seg["speed"],
        "fx": round(fx, 4),
        "fy": round(fy, 4),
        "zoom": float(seg["crop"].get("zoom", 1.0)),
        "mode": seg["crop"].get("mode", "auto"),
        "w": out_w,
        "h": out_h,
        "fps": out_fps,
        "fade_ms": fade_ms,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:24]


def build_beat_filter(src_dur: float, out_dur: float, speed: float, fx: float, fy: float, zoom: float, out_w: int, out_h: int, out_fps: int, fade_s: float, has_audio: bool) -> str:
    """Filter graph for one beat master: video crop/scale/speed + audio tempo/fades."""
    wz, hz = _even(out_w * zoom), _even(out_h * zoom)
    vchain = (
        f"[0:v]trim=start=0:end={src_dur:.3f},setpts=(PTS-STARTPTS)/{speed:.4f},fps={out_fps},"
        f"scale={wz}:{hz}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={wz}:{hz}:(iw-{wz})*{fx:.4f}:(ih-{hz})*{fy:.4f}"
    )
    if (wz, hz) != (out_w, out_h):
        vchain += f",scale={out_w}:{out_h}:flags=lanczos"
    vchain += ",setsar=1,format=yuv420p[v]"
    if has_audio:
        achain = (
            f"[0:a]atrim=start=0:end={src_dur:.3f},asetpts=PTS-STARTPTS,atempo={speed:.4f},"
            "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
        )
        fade = min(fade_s, out_dur / 4.0)
        if fade > 0.001:
            achain += f",afade=t=in:st=0:d={fade:.3f},afade=t=out:st={max(0.0, out_dur - fade):.3f}:d={fade:.3f}"
        achain += "[a]"
    else:
        achain = "[1:a]anull[a]"
    return ";\n".join([vchain, achain])


def _render_beat(source_path, src_start: float, src_dur: float, out_dur: float, speed: float, fx: float, fy: float, zoom: float, out_w: int, out_h: int, out_fps: int, fade_s: float, has_audio: bool, beat_path: Path, threads: int) -> None:
    beat_path.parent.mkdir(parents=True, exist_ok=True)
    # Unique per call: concurrent workers (threads or separate processes) never share a temp file.
    tmp = beat_path.with_name(f"{beat_path.stem}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp.mp4")
    filt = build_beat_filter(src_dur, out_dur, speed, fx, fy, zoom, out_w, out_h, out_fps, fade_s, has_audio)
    cmd = [
        find_tool("ffmpeg"), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
        "-ss", f"{src_start:.3f}", "-t", f"{src_dur:.3f}", "-i", str(source_path),
    ]
    if not has_audio:
        cmd += ["-f", "lavfi", "-t", f"{out_dur:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
    cmd += [
        "-filter_complex", filt, "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", "-r", str(out_fps),
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-t", f"{out_dur:.3f}", "-threads", str(threads), "-filter_complex_threads", "1",
        str(tmp),
    ]
    code, _out, err = run_capture(cmd, timeout=None)
    if code != 0:
        tail = "\n".join(err.strip().splitlines()[-20:])
        try:
            tmp.unlink()
        except OSError:
            pass
        raise FFmpegError("beat render failed", stderr=tail)
    try:
        os.replace(tmp, beat_path)
    except OSError:
        # Another worker (possibly another process) may have produced the same beat first.
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        if beat_path.exists() and beat_path.stat().st_size > 2000:
            return
        raise


def build_assembly_filter(resolved: dict, beat_count: int, captions_ass: str | None, sfx_paths: dict) -> dict:
    """Final assembly filter. Beats are inputs 0..beat_count-1; returns extra inputs + filter text."""
    inputs: list[str] = []
    chains: list[str] = []
    idx = beat_count
    for i in range(beat_count):
        chains.append(f"[{i}:v]setpts=PTS-STARTPTS[v{i}]")
        chains.append(f"[{i}:a]asetpts=PTS-STARTPTS[a{i}]")
    if beat_count == 1:
        chains.append("[v0]null[vcat]")
        chains.append("[a0]null[acat]")
    else:
        chains.append("".join(f"[v{i}][a{i}]" for i in range(beat_count)) + f"concat=n={beat_count}:v=1:a=1[vcat][acat]")

    if captions_ass:
        chains.append(f"[vcat]ass=filename={captions_ass}:fontsdir=fonts[vout]")
    else:
        chains.append("[vcat]null[vout]")

    total = float(resolved["total"])

    sfx_labels: list[str] = []
    for k, ev in enumerate(resolved.get("sfx_events", [])):
        inputs += ["-i", str(sfx_paths[ev["name"]])]
        ms = int(round(max(0.0, float(ev["at"])) * 1000))
        lab = f"sx{k}"
        chains.append(
            f"[{idx}:a]aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"volume={float(ev['gain_db']):.2f}dB,adelay={ms}|{ms}[{lab}]"
        )
        sfx_labels.append(lab)
        idx += 1

    music = resolved.get("music")
    music_in_label = None
    if music:
        inputs += ["-stream_loop", "-1", "-i", str(music["file"])]
        chains.append(
            f"[{idx}:a]aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"atrim=0:{total:.3f},asetpts=PTS-STARTPTS,volume={float(music['gain_db']):.2f}dB[mus0]"
        )
        music_in_label = "mus0"
        idx += 1

    use_music = music is not None
    use_sfx = bool(sfx_labels)
    voice_main = "acat"
    music_main = music_in_label
    if use_music and music.get("duck", True):
        chains.append("[acat]asplit=2[voice][vsc]")
        chains.append("[mus0][vsc]sidechaincompress=threshold=0.03:ratio=10:attack=20:release=300[musd]")
        voice_main, music_main = "voice", "musd"

    mix_labels = [f"[{voice_main}]"]
    if use_music and music_main:
        mix_labels.append(f"[{music_main}]")
    if use_sfx:
        if len(sfx_labels) == 1:
            sfx_all = sfx_labels[0]
        else:
            chains.append("".join(f"[{lab}]" for lab in sfx_labels) + f"amix=inputs={len(sfx_labels)}:normalize=0:duration=longest[sxall]")
            sfx_all = "sxall"
        mix_labels.append(f"[{sfx_all}]")

    if len(mix_labels) == 1:
        chains.append(f"[{voice_main}]anull[mix]")
    else:
        chains.append("".join(mix_labels) + f"amix=inputs={len(mix_labels)}:normalize=0:duration=first[mix]")

    au = resolved["audio"]
    chains.append(
        f"[mix]loudnorm=I={au['target_lufs']}:TP={au['true_peak']}:LRA=11,aresample=48000,alimiter=limit=0.97[aout]"
    )
    return {"inputs": inputs, "filter": ";\n".join(chains)}


def render_run(home, run_dir, *, preview: bool = False, out=None, threads: int | None = None, use_cache: bool = True, log=print) -> dict:
    """Render runs/<run>/edit.json to output.mp4 (or preview.mp4). Returns render info."""
    home = Path(home)
    run_dir = Path(run_dir)
    raw = read_json(run_dir / "edit.json")
    source_id = raw.get("source") or ""
    source = load_source(home, source_id)
    units = load_units(home, source_id)
    resolved = resolve(raw, units, source)

    idx_path = Path(home) / "sources" / source_id / "index.json"
    index_doc = read_json(idx_path) if idx_path.exists() else {}
    faces = index_doc.get("faces") or []

    media = source.get("media") or {}
    src_w = int(media.get("width") or 1920)
    src_h = int(media.get("height") or 1080)
    has_audio = bool(media.get("has_audio"))
    source_path = Path(source["path"])
    source_sha = source.get("sha256") or source_id

    if resolved.get("music"):
        mf = Path(resolved["music"]["file"]).expanduser()
        if not mf.is_absolute():
            cand = run_dir / mf
            mf = cand if cand.exists() else (Path.cwd() / mf)
        if not mf.exists():
            raise FileNotFoundError(f"music file not found: {resolved['music']['file']}")
        resolved["music"]["file"] = str(mf.resolve())

    write_json(run_dir / "edit.resolved.json", resolved)

    if preview:
        out_w, out_h = _even(resolved["width"] * 0.5), _even(resolved["height"] * 0.5)
        out_fps = min(24, resolved["fps"])
        vpreset, vcrf, abr = "ultrafast", "30", "128k"
    else:
        out_w, out_h, out_fps = resolved["width"], resolved["height"], resolved["fps"]
        vpreset = os.environ.get("CLIPPER_VPRESET", "veryfast")
        vcrf = os.environ.get("CLIPPER_VCRF", "20")
        abr = "192k"

    captions_ass = None
    cap_stats = None
    if resolved["captions"]["enabled"]:
        copy_fonts(run_dir)
        captions_ass = "captions.ass"
        cap_stats = build_ass(resolved, resolved["captions"]["preset"], run_dir / captions_ass, canvas_w=out_w, canvas_h=out_h)

    sfx_map = ensure_sfx(home_sfx_dir(home))
    threads_n = int(threads or os.environ.get("CLIPPER_THREADS", "2"))
    fade_ms = float(resolved["audio"]["fade_ms"])
    fade_s = fade_ms / 1000.0
    cache_dir = Path(home) / "cache" / "beats"
    cache_dir.mkdir(parents=True, exist_ok=True)

    beat_paths: list[Path] = []
    hits = 0
    misses = 0
    for seg in resolved["segments"]:
        fx, fy = crop_fractions(seg["crop"], src_w, src_h, out_w, out_h, faces, seg["src_start"], seg["src_end"])
        key = beat_key(source_sha, seg, fx, fy, out_w, out_h, out_fps, fade_ms)
        bp = cache_dir / f"{key}.mp4"
        with _beat_lock(key):
            if use_cache and bp.exists() and bp.stat().st_size > 2000:
                hits += 1
            else:
                misses += 1
                _render_beat(
                    source_path, seg["src_start"], seg["src_end"] - seg["src_start"], seg["t_end"] - seg["t_start"],
                    seg["speed"], fx, fy, float(seg["crop"].get("zoom", 1.0)),
                    out_w, out_h, out_fps, fade_s, has_audio, bp, threads_n,
                )
        beat_paths.append(bp)

    built = build_assembly_filter(resolved, len(beat_paths), captions_ass, sfx_map)
    filter_path = run_dir / "filter.txt"
    filter_path.write_text(built["filter"], encoding="utf-8")
    write_json(run_dir / "filter.inputs.json", built["inputs"])

    beat_inputs: list[str] = []
    for bp in beat_paths:
        beat_inputs += ["-i", str(bp)]

    out_path = Path(out) if out else (run_dir / ("preview.mp4" if preview else "output.mp4"))
    if not out_path.is_absolute():
        out_path = (run_dir / out_path).resolve()

    cmd = [
        find_tool("ffmpeg"), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
        *beat_inputs, *built["inputs"],
        "-/filter_complex", str(filter_path),
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", vpreset, "-crf", vcrf, "-pix_fmt", "yuv420p", "-r", str(out_fps),
        "-c:a", "aac", "-b:a", abr, "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart",
        "-threads", str(threads_n), "-filter_complex_threads", "1",
        "-t", f"{resolved['total']:.3f}",
        "-metadata", f"title={resolved.get('title') or 'clip'}",
        str(out_path),
    ]
    log(f"[render] {len(resolved['segments'])} segments ({hits} cached, {misses} new), {resolved['total']:.1f}s, {out_w}x{out_h}@{out_fps}fps, mode={'preview' if preview else 'final'}")
    t0 = time.time()
    code, _o, err = run_capture(cmd, cwd=run_dir)
    elapsed = round(time.time() - t0, 2)
    if code != 0:
        (run_dir / "render.error.txt").write_text(err, encoding="utf-8")
        tail = "\n".join(err.strip().splitlines()[-25:])
        raise FFmpegError(f"ffmpeg render failed (exit {code}); see render.error.txt", stderr=tail)

    info = {
        "rendered_at": now_iso(),
        "mode": "preview" if preview else "final",
        "out": str(out_path),
        "size_bytes": out_path.stat().st_size if out_path.exists() else 0,
        "seconds": elapsed,
        "width": out_w,
        "height": out_h,
        "fps": out_fps,
        "total": resolved["total"],
        "segments": len(resolved["segments"]),
        "beats": len(beat_paths),
        "cache_hits": hits,
        "cache_misses": misses,
        "sfx_events": len(resolved.get("sfx_events", [])),
        "captions": cap_stats,
    }
    write_json(run_dir / "render.json", info)
    log(f"[render] done in {elapsed}s ({hits}/{len(beat_paths)} beats cached) -> {out_path}")
    return info
