"""Index a source once: speech segments, loudness, scene cuts, face positions, transcript units.

Everything streams through ffmpeg/subprocess or reads capped frames; nothing loads the full video.
"""

from __future__ import annotations

import array
import math
import re
import subprocess
from pathlib import Path

from .acquire import load_source
from .ffmpeg import ToolMissing, find_tool, probe_summary, run_capture
from .transcript import (
    build_units_from_cues,
    build_units_from_words,
    load_transcript_file,
    render_transcript_md,
    render_transcript_txt,
)
from .util import now_iso, sources_dir, write_json

FRAME_MS = 100  # loudness frame size: 0.1 s


def speech_segments(path, duration: float, noise_db: float = -35.0, min_sil: float = 0.35, timeout=None) -> list[tuple]:
    """Speech intervals as the complement of ffmpeg silencedetect output."""
    args = [
        find_tool("ffmpeg"), "-hide_banner", "-nostdin", "-i", str(path), "-vn",
        "-af", f"silencedetect=noise={noise_db}dB:d={min_sil}", "-f", "null", "-",
    ]
    code, _out, err = run_capture(args, timeout=timeout)
    if code != 0:
        raise RuntimeError("silencedetect failed: " + "\n".join(err.splitlines()[-5:]))
    starts = [float(x) for x in re.findall(r"silence_start:\s*(-?[0-9.]+)", err)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*([0-9.]+)", err)]
    silences = []
    for i, s in enumerate(starts):
        e = ends[i] if i < len(ends) else duration
        s = max(0.0, s)
        if e > s:
            silences.append((s, min(e, duration)))
    segs = []
    cur = 0.0
    for s, e in silences:
        if s - cur > 0.05:
            segs.append((round(cur, 3), round(s, 3)))
        cur = max(cur, e)
    if duration - cur > 0.05:
        segs.append((round(cur, 3), round(duration, 3)))
    if not segs:
        segs = [(0.0, round(duration, 3))]
    return segs


def loudness_profile(path, timeout=None) -> list[float]:
    """dBFS per 0.1 s frame, decoded through a pipe as mono 16 kHz s16le (low memory)."""
    proc = subprocess.Popen(
        [find_tool("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(path),
         "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    frames: list[float] = []
    block_bytes = 1600 * 2  # 0.1 s at 16 kHz mono s16le
    buf = bytearray()
    try:
        while True:
            chunk = proc.stdout.read(block_bytes * 32)
            if not chunk:
                break
            buf.extend(chunk)
            while len(buf) >= block_bytes:
                seg = bytes(buf[:block_bytes])
                del buf[:block_bytes]
                arr = array.array("h")
                arr.frombytes(seg)
                sq = sum(x * x for x in arr) / len(arr)
                frames.append(round(10.0 * math.log10(sq / (32768.0 * 32768.0)), 1) if sq > 0 else -120.0)
    finally:
        try:
            proc.wait(timeout=timeout)
        except Exception:
            proc.kill()
    return frames


def scene_cuts(path, threshold: float = 0.3, timeout=None) -> list[float]:
    """Keyframe-only scene change timestamps (seconds)."""
    args = [
        find_tool("ffmpeg"), "-hide_banner", "-nostdin", "-i", str(path), "-an",
        "-skip_frame", "nokey", "-vf", f"select='gt(scene,{threshold})',metadata=print",
        "-f", "null", "-",
    ]
    code, _out, err = run_capture(args, timeout=timeout)
    if code != 0:
        return []
    times = sorted({round(float(x), 3) for x in re.findall(r"pts_time:([0-9.]+)", err)})
    return times


def face_profile(path, duration: float, sample_fps: float = 0.5) -> list[dict] | None:
    """Face centres over time using OpenCV's bundled Haar cascade, when opencv is installed."""
    try:
        import cv2  # type: ignore
    except Exception:
        return None
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return None
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(fps / sample_fps)))
    cascade_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
    cascade = cv2.CascadeClassifier(str(cascade_path))
    out: list[dict] = []
    idx = 0
    try:
        while True:
            if not cap.grab():
                break
            if idx % step == 0:
                ok, frame = cap.retrieve()
                if ok and frame is not None:
                    h, w = frame.shape[:2]
                    if w > 0 and h > 0:
                        small_w = 640
                        small = cv2.resize(frame, (small_w, max(1, int(h * small_w / w))))
                        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                        faces = cascade.detectMultiScale(gray, 1.1, 5, minSize=(36, 36))
                        t = round(idx / fps, 2)
                        if len(faces):
                            boxes = sorted(
                                (((x + fw / 2) / small.shape[1], (y + fh / 2) / small.shape[0], fw / small.shape[1]) for x, y, fw, fh in faces),
                                key=lambda r: -r[2],
                            )
                            out.append({"t": t, "x": round(boxes[0][0], 4), "y": round(boxes[0][1], 4), "w": round(boxes[0][2], 4), "n": len(faces)})
                        else:
                            out.append({"t": t, "x": None, "y": None, "w": 0.0, "n": 0})
            idx += 1
    finally:
        cap.release()
    return out


def transcribe_asr(path, model_name: str = "base", language: str | None = None, device: str = "auto") -> tuple[list[dict], dict]:
    """Local speech-to-text with faster-whisper (optional dependency `[asr]`)."""
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except Exception as exc:  # pragma: no cover - depends on optional install
        raise ToolMissing("faster-whisper is not installed. Run: pip install -e \".[asr]\"") from exc

    dev = device
    compute = "int8"
    if dev == "auto":
        dev = "cpu"
        try:
            import torch  # type: ignore

            if torch.cuda.is_available():
                dev, compute = "cuda", "float16"
        except Exception:
            dev = "cpu"
    model = WhisperModel(model_name, device=dev, compute_type=compute)
    segments, info = model.transcribe(
        str(path), language=language or None, word_timestamps=True, vad_filter=True,
        beam_size=5, condition_on_previous_text=False,
    )
    words: list[dict] = []
    for seg in segments:
        for w in seg.words or []:
            token = (w.word or "").strip()
            if token:
                words.append({"w": token, "s": round(float(w.start), 3), "e": round(float(w.end), 3)})
    meta = {
        "language": getattr(info, "language", None),
        "language_probability": round(float(getattr(info, "language_probability", 0.0) or 0.0), 3),
        "model": model_name,
        "device": dev,
    }
    return words, meta


def run_index(
    home,
    source_id: str,
    *,
    asr: bool = False,
    model: str = "base",
    language: str | None = None,
    transcript: str | None = None,
    faces: bool = True,
    scenes: bool = True,
    noise_db: float = -35.0,
    silence_dur: float = 0.35,
    log=print,
) -> dict:
    """Build index.json, units.json and transcript files for one source. Idempotent."""
    home = Path(home)
    source = load_source(home, source_id)
    path = Path(source["path"])
    media = probe_summary(path)
    duration = float(media["duration"])
    sdir = sources_dir(home) / source_id

    log(f"[index] speech/silence scan ({duration:.0f}s source)...")
    speech = speech_segments(path, duration, noise_db=noise_db, min_sil=silence_dur) if media.get("has_audio") else [(0.0, duration)]
    log(f"[index] speech segments: {len(speech)}")

    log("[index] loudness profile (streamed)...")
    frames = loudness_profile(path) if media.get("has_audio") else []

    sc: list[float] = []
    if scenes:
        log("[index] scene cuts...")
        sc = scene_cuts(path)

    faces_data = None
    faces_ok = False
    if faces:
        log("[index] face positions (optional, sampled)...")
        faces_data = face_profile(path, duration)
        faces_ok = faces_data is not None

    units: list[dict] = []
    kind = "none"
    tmeta: dict = {"kind": "none", "language": language, "has_word_times": False}
    if transcript:
        kind, data = load_transcript_file(transcript)
        if kind == "words":
            units = build_units_from_words(data, speech, duration, frames)
            tmeta = {"kind": "words", "language": language, "has_word_times": True, "origin": str(transcript)}
        else:
            units = build_units_from_cues(data, speech, duration, frames)
            tmeta = {"kind": "cues", "language": language, "has_word_times": False, "origin": str(transcript)}
        log(f"[index] transcript file: {len(units)} units ({kind})")
    elif asr:
        log(f"[index] transcribing with faster-whisper ({model})...")
        words, ameta = transcribe_asr(path, model_name=model, language=language)
        units = build_units_from_words(words, speech, duration, frames)
        tmeta = {"kind": "asr", "language": ameta.get("language"), "has_word_times": True, "model": ameta.get("model"), "device": ameta.get("device")}
        log(f"[index] ASR: {len(words)} words -> {len(units)} units, language={ameta.get('language')}")

    index_doc = {
        "version": 1,
        "source": source_id,
        "indexed_at": now_iso(),
        "media": media,
        "speech_segments": [{"start": a, "end": b} for a, b in speech],
        "silence_db": noise_db,
        "silence_min_s": silence_dur,
        "scenes": sc,
        "faces_available": faces_ok,
        "faces": faces_data if faces_data is not None else [],
        "transcript": tmeta,
    }
    units_doc = {
        "version": 1,
        "source": source_id,
        "language": tmeta.get("language"),
        "has_word_times": bool(tmeta.get("has_word_times")),
        "units": units,
    }
    write_json(sdir / "index.json", index_doc)
    write_json(sdir / "units.json", units_doc)
    (sdir / "transcript.md").write_text(render_transcript_md(source, units_doc, index_doc), encoding="utf-8")
    (sdir / "transcript.txt").write_text(render_transcript_txt(units_doc), encoding="utf-8")
    summary = {
        "source": source_id,
        "duration": duration,
        "speech_segments": len(speech),
        "scenes": len(sc),
        "faces_available": faces_ok,
        "units": len(units),
        "transcript": tmeta,
    }
    write_json(sdir / "index.summary.json", summary)
    return summary
