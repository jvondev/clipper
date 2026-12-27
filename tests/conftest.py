"""Shared pytest helpers."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def ffmpeg_available() -> bool:
    try:
        from clipper.ffmpeg import find_tool

        find_tool("ffmpeg")
        find_tool("ffprobe")
        return True
    except Exception:
        return False


@pytest.fixture(scope="session")
def sample(tmp_path_factory):
    """Synthetic 14s 1920x1080 video + transcript fixtures (needs ffmpeg)."""
    if not ffmpeg_available():
        pytest.skip("ffmpeg/ffprobe not available")
    out = tmp_path_factory.mktemp("sample")
    proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "make_sample.py"), str(out)], capture_output=True, text=True)
    if proc.returncode != 0:
        pytest.skip("could not create sample: " + (proc.stderr or "")[-300:])
    return out
