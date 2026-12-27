"""Generate a tiny synthetic test video plus transcript fixtures (stdlib + ffmpeg).

Usage: python scripts/make_sample.py [out_dir]
"""

from __future__ import annotations

import json
import math
import struct
import subprocess
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "tests" / "fixtures"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def find_ffmpeg() -> str:
    try:
        from clipper.ffmpeg import find_tool

        return find_tool("ffmpeg")
    except Exception:
        return "ffmpeg"

CUES = [
    (0.6, 3.3, "Most people think you need money to make money."),
    (4.5, 7.3, "That is completely wrong, and here is why."),
    (8.5, 11.3, "The first thing you actually need is a skill someone will pay for."),
    (12.5, 13.9, "Start with what you already know."),
]
DURATION = 14.0


def make_wav(path: Path) -> None:
    sr = 48000
    n = int(sr * DURATION)
    buf = [0.0] * n
    for s, e, _t in CUES:
        for i in range(int(s * sr), int(e * sr)):
            t = i / sr
            buf[i] = 0.28 * math.sin(2 * math.pi * 330 * t) * (0.6 + 0.4 * math.sin(2 * math.pi * 4 * t))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"".join(struct.pack("<h", int(max(-1.0, min(1.0, v)) * 32767)) for v in buf))


def words_for(text: str, start: float, end: float) -> list[dict]:
    tokens = text.split()
    weights = [len(t) + 1 for t in tokens]
    total = float(sum(weights))
    span = end - start
    out, t = [], start
    for tok, wt in zip(tokens, weights, strict=True):
        d = span * wt / total
        out.append({"w": tok, "s": round(t, 3), "e": round(t + d, 3)})
        t += d
    return out


def srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def make_srt() -> str:
    blocks = []
    for i, (s, e, text) in enumerate(CUES, 1):
        blocks.append(f"{i}\n{srt_time(s)} --> {srt_time(e)}\n{text}\n")
    return "\n".join(blocks)


def make_words() -> list[dict]:
    words = []
    for s, e, text in CUES:
        words.extend(words_for(text, s, e))
    return words


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    wav = OUT / "sample.wav"
    make_wav(wav)
    (OUT / "sample.srt").write_text(make_srt(), encoding="utf-8")
    (OUT / "sample.words.json").write_text(json.dumps({"words": make_words()}, indent=1), encoding="utf-8")
    mp4 = OUT / "sample.mp4"
    ffmpeg = find_ffmpeg()
    cmd = [
        ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc2=size=1920x1080:rate=30:duration={DURATION}",
        "-i", str(wav),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-shortest",
        str(mp4),
    ]
    subprocess.run(cmd, check=True)
    try:
        wav.unlink()
    except OSError:
        pass
    print(f"fixtures -> {OUT}: {mp4.name} ({mp4.stat().st_size} bytes), sample.srt, sample.words.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
