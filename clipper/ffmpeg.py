"""FFmpeg/ffprobe discovery and process helpers. Everything streams through subprocesses."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from .util import repo_root


class ToolMissing(RuntimeError):
    pass


class FFmpegError(RuntimeError):
    def __init__(self, message: str, stderr: str = ""):
        super().__init__(message)
        self.stderr = stderr


def _tool_candidates(name: str):
    exe = name + (".exe" if os.name == "nt" else "")
    for d in (
        Path.home() / ".clipper" / "bin",
        Path(os.environ.get("LOCALAPPDATA", "")) / "clipper" / "bin",
        Path.cwd() / "tools" / "ffmpeg",
        repo_root() / "tools" / "ffmpeg",
    ):
        yield d / exe


def find_tool(name: str) -> str:
    """Locate ffmpeg or ffprobe: env override, PATH, then local tool folders."""
    env = os.environ.get("CLIPPER_" + name.upper())
    if env and Path(env).exists():
        return str(env)
    found = shutil.which(name)
    if found:
        return found
    for cand in _tool_candidates(name):
        if cand.exists():
            return str(cand)
    raise ToolMissing(
        f"{name} not found. Install FFmpeg and put it on PATH, or set CLIPPER_{name.upper()}, "
        f"or run `clipper doctor` for hints."
    )


def run_capture(args, cwd=None, timeout=None):
    """Run a command, return (returncode, stdout, stderr) as text."""
    proc = subprocess.run(
        [str(a) for a in args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        timeout=timeout,
    )
    out = proc.stdout.decode("utf-8", "replace") if proc.stdout else ""
    err = proc.stderr.decode("utf-8", "replace") if proc.stderr else ""
    return proc.returncode, out, err


def run_ffmpeg(args, cwd=None, timeout=None, loglevel: str = "error") -> str:
    """Run ffmpeg; raise FFmpegError with stderr tail on failure; return stderr text."""
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-nostdin", "-y", "-loglevel", loglevel, *[str(a) for a in args]]
    code, _out, err = run_capture(cmd, cwd=cwd, timeout=timeout)
    if code != 0:
        tail = "\n".join(err.strip().splitlines()[-25:])
        raise FFmpegError(f"ffmpeg failed (exit {code})", stderr=tail)
    return err


def ffprobe(path) -> dict:
    """Raw ffprobe JSON for a media file."""
    cmd = [
        find_tool("ffprobe"),
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    code, out, err = run_capture(cmd, timeout=120)
    if code != 0:
        raise FFmpegError(f"ffprobe failed for {path}", stderr=err[-2000:])
    return json.loads(out or "{}")


def _fraction(value, default: float = 0.0) -> float:
    try:
        if not value:
            return default
        if "/" in str(value):
            num, den = str(value).split("/", 1)
            den_f = float(den)
            return float(num) / den_f if den_f else default
        return float(value)
    except (ValueError, ZeroDivisionError):
        return default


def probe_summary(path) -> dict:
    """Normalized media facts used across the pipeline."""
    info = ffprobe(path)
    streams = info.get("streams", []) or []
    fmt = info.get("format", {}) or {}
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if v is None:
        raise FFmpegError(f"no video stream in {path}")
    fps = _fraction(v.get("avg_frame_rate")) or _fraction(v.get("r_frame_rate"))
    duration = 0.0
    for cand in (fmt.get("duration"), v.get("duration")):
        try:
            duration = float(cand)
            if duration > 0:
                break
        except (TypeError, ValueError):
            continue
    size = 0
    try:
        size = int(fmt.get("size") or 0)
    except (TypeError, ValueError):
        size = Path(path).stat().st_size if Path(path).exists() else 0
    return {
        "duration": round(duration, 3),
        "width": int(v.get("width") or 0),
        "height": int(v.get("height") or 0),
        "fps": round(fps, 3),
        "vcodec": v.get("codec_name"),
        "acodec": a.get("codec_name") if a else None,
        "has_audio": a is not None,
        "audio_rate": int(a.get("sample_rate") or 0) if a else 0,
        "audio_channels": int(a.get("channels") or 0) if a else 0,
        "size_bytes": size,
    }
