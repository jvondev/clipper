"""Ingest: register a local video (or a URL via yt-dlp) as a source in the library."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from .ffmpeg import ToolMissing, probe_summary, run_capture
from .util import now_iso, read_json, sha256_file, slugify, sources_dir, write_json


def is_url(value) -> bool:
    return bool(re.match(r"^https?://", str(value), re.I))


def download_url(url: str, cache_dir: Path, timeout=None) -> Path:
    """Download a video with yt-dlp (must be installed). Returns the local file path."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    out_tmpl = str(cache_dir / "download.%(ext)s")
    base = ["-f", "bv*[height<=1080]+ba/b[height<=1080]/b", "--merge-output-format", "mp4", "-o", out_tmpl, url]
    ytdlp = shutil.which("yt-dlp")
    if ytdlp:
        cmd = [ytdlp, *base]
    else:
        cmd = ["python", "-m", "yt_dlp", *base]
    code, _out, err = run_capture(cmd, timeout=timeout)
    if code != 0:
        raise ToolMissing(
            "Could not download the URL. yt-dlp is required (`pip install yt-dlp`). "
            "Only download footage you are allowed to use (campaign kits, your own, licensed).\n" + err[-800:]
        )
    files = sorted(cache_dir.glob("download.*"))
    if not files:
        raise RuntimeError("yt-dlp finished but produced no file")
    return files[0]


def load_source(home, source_id: str) -> dict:
    path = sources_dir(home) / source_id / "source.json"
    if not path.exists():
        raise KeyError(f"unknown source: {source_id}")
    return read_json(path)


def find_source_id(home, ref: str) -> str | None:
    """Accept an exact id or a unique prefix."""
    sdir = sources_dir(home)
    if not sdir.exists():
        return None
    ids = [p.name for p in sdir.iterdir() if p.is_dir()]
    if ref in ids:
        return ref
    matches = [i for i in ids if i.startswith(ref)]
    return matches[0] if len(matches) == 1 else None


def list_sources(home) -> list[dict]:
    sdir = sources_dir(home)
    out = []
    if sdir.exists():
        for p in sorted(sdir.iterdir()):
            f = p / "source.json"
            if f.exists():
                out.append(read_json(f))
    return out


def ingest(home, path_or_url: str, name: str | None = None, title: str | None = None, timeout=None) -> dict:
    """Register a source. Returns the source record plus `already` flag."""
    home = Path(home)
    if is_url(path_or_url):
        cache = home / "cache" / "downloads" / slugify(path_or_url.split("//")[-1][:60])
        path = download_url(path_or_url, cache, timeout=timeout)
        origin = "url"
    else:
        path = Path(path_or_url).expanduser()
        if not path.exists():
            raise FileNotFoundError(f"input not found: {path}")
        path = path.resolve()
        origin = "local"

    media = probe_summary(path)
    sha = sha256_file(path)
    source_id = "src-" + sha[:10]
    sdir = sources_dir(home) / source_id
    record_path = sdir / "source.json"
    if record_path.exists():
        rec = read_json(record_path)
        rec["already"] = True
        return rec

    sdir.mkdir(parents=True, exist_ok=True)
    rec = {
        "id": source_id,
        "name": slugify(name or path.stem),
        "title": title or path.stem,
        "path": str(path),
        "origin": origin,
        "sha256": sha,
        "added_at": now_iso(),
        "media": media,
    }
    write_json(record_path, rec)
    rec["already"] = False
    return rec
