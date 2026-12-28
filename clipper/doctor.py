"""Environment checks: ffmpeg/ffprobe, required filters and encoders, fonts, optional deps, RAM, disk."""

from __future__ import annotations

import os
import shutil
import sys

from .ffmpeg import ToolMissing, find_tool, run_capture
from .util import free_ram_gb, home_dir, package_data

REQUIRED_FILTERS = (
    "ass", "subtitles", "loudnorm", "sidechaincompress", "silencedetect", "blackdetect", "freezedetect",
    "amix", "adelay", "atempo", "concat", "afade", "alimiter", "scale", "crop", "fps", "aresample",
    "aformat", "atrim", "apad", "asplit", "anull", "trim", "setpts", "select",
)
REQUIRED_ENCODERS = ("libx264", "aac")


def _importable(mod: str) -> bool:
    try:
        __import__(mod)
        return True
    except Exception:
        return False


def run_doctor(home=None) -> dict:
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str, critical: bool = False):
        checks.append({"name": name, "ok": bool(ok), "detail": detail, "critical": bool(critical)})

    add("python", sys.version_info >= (3, 11), sys.version.split()[0], critical=True)
    try:
        h = home_dir(home)
        probe_file = h / ".doctor.tmp"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink()
        add("home_writable", True, str(h), critical=True)
    except Exception as exc:
        h = None
        add("home_writable", False, str(exc), critical=True)

    for name in ("ffmpeg", "ffprobe"):
        try:
            path = find_tool(name)
            code, out, _err = run_capture([path, "-version"], timeout=30)
            ver = out.splitlines()[0] if code == 0 and out else "unknown"
            add(name, code == 0, f"{path} :: {ver}", critical=True)
        except ToolMissing as exc:
            add(name, False, str(exc), critical=True)

    try:
        ff = find_tool("ffmpeg")
        code, out, _err = run_capture([ff, "-hide_banner", "-filters"], timeout=60)
        missing = [f for f in REQUIRED_FILTERS if f" {f} " not in out]
        add("filters", not missing, "missing: " + ", ".join(missing) if missing else f"{len(REQUIRED_FILTERS)} required filters present", critical=True)
        code, out, _err = run_capture([ff, "-hide_banner", "-encoders"], timeout=60)
        missing_enc = [e for e in REQUIRED_ENCODERS if e not in out]
        add("encoders", not missing_enc, "missing: " + ", ".join(missing_enc) if missing_enc else "libx264 + aac present", critical=True)
    except ToolMissing as exc:
        add("filters", False, str(exc), critical=True)

    fonts = sorted((package_data() / "fonts").glob("*.ttf"))
    add("fonts", len(fonts) >= 2, ", ".join(f.name for f in fonts) or "no bundled fonts", critical=True)

    if h is not None:
        try:
            du = shutil.disk_usage(str(h))
            add("disk_free", du.free > 1.5 * 1024 ** 3, f"{du.free / 1024 ** 3:.1f} GB free", critical=True)
        except Exception as exc:
            add("disk_free", False, str(exc), critical=False)

    ram = free_ram_gb()
    add("ram_free", ram is None or ram > 0.6, f"{ram:.2f} GB available" if ram is not None else "unknown", critical=False)
    add("cpu", True, f"{os.cpu_count()} logical cores", critical=False)

    add("optional_asr", True, "faster-whisper installed" if _importable("faster_whisper") else "not installed (pip install -e \".[asr]\" to enable --asr)", critical=False)
    add("optional_vision", True, "opencv installed (face tracking active)" if _importable("cv2") else "not installed (face tracking skipped; centre crop used)", critical=False)
    add("optional_ytdlp", True, "yt-dlp installed" if shutil.which("yt-dlp") else "not installed (URL ingest unavailable)", critical=False)

    critical_ok = all(c["ok"] for c in checks if c["critical"])
    return {"ok": critical_ok, "home": str(h) if h else None, "checks": checks}


def format_doctor(doc: dict) -> str:
    lines = [f"clipper doctor - {'OK' if doc.get('ok') else 'PROBLEMS FOUND'} (home: {doc.get('home')})"]
    for c in doc["checks"]:
        mark = "ok  " if c["ok"] else ("FAIL" if c["critical"] else "warn")
        lines.append(f"  [{mark}] {c['name']}: {c['detail']}")
    return "\n".join(lines) + "\n"
