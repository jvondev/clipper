"""Small shared helpers: paths, hashing, JSON, time parsing, idea fingerprints."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

# Words ignored when fingerprinting an idea for duplicate detection.
_STOP_WORDS = frozenset(
    """
    a an the and or but if then than so of to in on at by for from with as is are was were be been being am do does did
    have has had will would can could should may might must this that these those it its its he she they them his her
    their we you your i me my mine our ours not no yes very just also too more most much many some any all each every
    about into over under again further once here there when where why how what which who whom while because before after
    """.split()
)


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def package_data() -> Path:
    return Path(__file__).resolve().parent / "data"


def home_dir(explicit: str | os.PathLike | None = None) -> Path:
    """State home. Precedence: --home, $CLIPPER_HOME, ./.clipper in the working directory."""
    if explicit:
        p = Path(explicit).expanduser()
    elif os.environ.get("CLIPPER_HOME"):
        p = Path(os.environ["CLIPPER_HOME"]).expanduser()
    else:
        p = Path.cwd() / ".clipper"
    for sub in ("sources", "runs", "sfx", "cache"):
        (p / sub).mkdir(parents=True, exist_ok=True)
    return p.resolve()


def sources_dir(home) -> Path:
    return Path(home) / "sources"


def runs_dir(home) -> Path:
    return Path(home) / "runs"


def sfx_dir(home) -> Path:
    return Path(home) / "sfx"


def slugify(text: str, maxlen: int = 40) -> str:
    t = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii").lower()
    t = re.sub(r"[^a-z0-9]+", "-", t).strip("-")
    return (t[:maxlen].strip("-") or "clip")


def sha256_file(path, chunk_size: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def write_json(path, data, indent: int = 2) -> None:
    """Atomic write: temp file in the same directory, then replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=indent, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def fmt_clock(sec: float) -> str:
    """MM:SS.d for short clips, H:MM:SS.d past an hour."""
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    if h:
        return f"{h}:{m:02d}:{s:04.1f}"
    return f"{m:02d}:{s:04.1f}"


def parse_time(value) -> float:
    """Accepts seconds ("83.4") or clock strings ("1:23.4", "01:02:03.5")."""
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s:
        raise ValueError("empty time value")
    if ":" in s:
        total = 0.0
        for part in s.split(":"):
            total = total * 60.0 + float(part)
        return total
    return float(s)


def idea_tokens(text: str) -> frozenset[str]:
    words = re.findall(r"[a-z0-9]+", str(text).lower())
    return frozenset(w for w in words if w not in _STOP_WORDS and len(w) > 2)


def idea_similarity(a, b) -> float:
    """Jaccard similarity between two idea token sets (or raw texts)."""
    ta = a if isinstance(a, frozenset) else idea_tokens(a)
    tb = b if isinstance(b, frozenset) else idea_tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def free_ram_gb() -> float | None:
    """Available physical memory in GB, or None when it cannot be read."""
    try:
        if os.name == "nt":
            import ctypes

            class _MemStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            st = _MemStatus()
            st.dwLength = ctypes.sizeof(_MemStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return st.ullAvailPhys / (1024 ** 3)
        else:
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / (1024 ** 2)
    except Exception:
        return None
    return None
