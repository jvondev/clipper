"""Procedural CC0 sound effects generated locally (standard library only, deterministic)."""

from __future__ import annotations

import math
import random
import wave
from array import array
from pathlib import Path

SR = 44100
NAMES = ("whoosh", "pop", "impact", "riser", "ding", "click")


def _write_wav(path: Path, samples: list[float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = array("h", (int(max(-1.0, min(1.0, s)) * 32767) for s in samples))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(data.tobytes())


def _whoosh() -> list[float]:
    n = int(SR * 0.38)
    rnd = random.Random(7)
    out, lp = [], 0.0
    for i in range(n):
        t = i / n
        fc = 0.05 + 0.35 * math.sin(math.pi * t)
        x = rnd.uniform(-1, 1)
        lp += fc * (x - lp)
        out.append(lp * 1.6 * (math.sin(math.pi * t) ** 1.4))
    return out


def _pop() -> list[float]:
    n = int(SR * 0.085)
    out, phase = [], 0.0
    for i in range(n):
        t = i / n
        f = 720 - 420 * t
        phase += 2 * math.pi * f / SR
        out.append(0.55 * math.sin(phase) * math.exp(-5.0 * t))
    return out


def _impact() -> list[float]:
    n = int(SR * 0.42)
    rnd = random.Random(3)
    out, phase = [], 0.0
    for i in range(n):
        t = i / n
        f = 78 - 32 * t
        phase += 2 * math.pi * f / SR
        thump = math.sin(phase) * math.exp(-4.5 * t)
        click = rnd.uniform(-1, 1) * math.exp(-60.0 * t) * 0.5
        out.append(0.75 * thump + click)
    return out


def _riser() -> list[float]:
    n = int(SR * 0.55)
    out, phase = [], 0.0
    for i in range(n):
        t = i / n
        f = 180 * (5.2 ** t)
        phase += 2 * math.pi * f / SR
        env = (t ** 1.6) * (1.0 - 0.35 * t)
        out.append(0.4 * math.sin(phase) * env)
    return out


def _ding() -> list[float]:
    n = int(SR * 0.6)
    out = []
    for i in range(n):
        t = i / SR
        env = math.exp(-5.5 * t)
        out.append(0.35 * env * (math.sin(2 * math.pi * 880 * t) + 0.45 * math.sin(2 * math.pi * 1320 * t)))
    return out


def _click() -> list[float]:
    n = int(SR * 0.035)
    rnd = random.Random(1)
    return [rnd.uniform(-1, 1) * math.exp(-90.0 * i / n) * 0.6 for i in range(n)]


_GEN = {"whoosh": _whoosh, "pop": _pop, "impact": _impact, "riser": _riser, "ding": _ding, "click": _click}


def ensure_sfx(sfx_dir) -> dict[str, Path]:
    """Generate the small SFX pack once; returns name -> wav path."""
    d = Path(sfx_dir)
    d.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    for name in NAMES:
        p = d / f"{name}.wav"
        if not p.exists() or p.stat().st_size < 200:
            _write_wav(p, _GEN[name]())
        out[name] = p
    return out


def list_sfx(sfx_dir) -> list[dict]:
    d = Path(sfx_dir)
    rows = []
    for name in NAMES:
        p = d / f"{name}.wav"
        rows.append({"name": name, "exists": p.exists(), "path": str(p)})
    return rows
