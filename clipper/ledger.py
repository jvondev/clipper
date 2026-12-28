"""Ledger: SQLite record of sources, runs, ideas (dedupe), posts and metrics."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .util import idea_similarity, idea_tokens, now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
  id TEXT PRIMARY KEY,
  name TEXT,
  title TEXT,
  path TEXT,
  sha256 TEXT,
  duration REAL,
  width INTEGER,
  height INTEGER,
  fps REAL,
  indexed INTEGER DEFAULT 0,
  units INTEGER DEFAULT 0,
  added_at TEXT
);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY,
  source_id TEXT,
  name TEXT,
  title TEXT,
  idea TEXT,
  status TEXT DEFAULT 'draft',
  qa_status TEXT,
  output TEXT,
  created_at TEXT,
  updated_at TEXT,
  meta TEXT
);
CREATE TABLE IF NOT EXISTS ideas (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT,
  source_id TEXT,
  text TEXT,
  norm TEXT,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS posts (
  run_id TEXT,
  platform TEXT,
  url TEXT,
  posted_at TEXT,
  PRIMARY KEY (run_id, platform, url)
);
CREATE TABLE IF NOT EXISTS metrics (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT,
  platform TEXT,
  at_hours REAL,
  views INTEGER,
  likes INTEGER,
  comments INTEGER,
  retention TEXT,
  fetched_at TEXT
);
"""


def db_path(home) -> Path:
    return Path(home) / "ledger.db"


def _conn(home):
    conn = sqlite3.connect(str(db_path(home)))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def init(home) -> Path:
    with closing(_conn(home)):
        pass
    return db_path(home)


def upsert_source(home, source: dict, indexed: bool | None = None, units: int | None = None) -> None:
    media = source.get("media") or {}
    with closing(_conn(home)) as conn:
        row = conn.execute("SELECT indexed, units FROM sources WHERE id=?", (source["id"],)).fetchone()
        idx = (1 if indexed else 0) if indexed is not None else (row["indexed"] if row else 0)
        un = units if units is not None else (row["units"] if row else 0)
        conn.execute(
            """INSERT INTO sources (id,name,title,path,sha256,duration,width,height,fps,indexed,units,added_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 name=excluded.name, title=excluded.title, path=excluded.path, sha256=excluded.sha256,
                 duration=excluded.duration, width=excluded.width, height=excluded.height, fps=excluded.fps,
                 indexed=excluded.indexed, units=excluded.units""",
            (
                source["id"], source.get("name"), source.get("title"), source.get("path"), source.get("sha256"),
                media.get("duration"), media.get("width"), media.get("height"), media.get("fps"), idx, un, source.get("added_at") or now_iso(),
            ),
        )
        conn.commit()


def add_run(home, run_id: str, source_id: str, name: str, title: str, idea: str) -> None:
    ts = now_iso()
    with closing(_conn(home)) as conn:
        conn.execute(
            """INSERT INTO runs (id,source_id,name,title,idea,status,created_at,updated_at,meta)
               VALUES (?,?,?,?,?,'draft',?,?,?)
               ON CONFLICT(id) DO UPDATE SET title=excluded.title, idea=excluded.idea, updated_at=excluded.updated_at""",
            (run_id, source_id, name, title, idea, ts, ts, json.dumps({})),
        )
        conn.commit()


def update_run(home, run_id: str, **fields) -> None:
    if not fields:
        return
    allowed = {"status", "qa_status", "output", "title", "idea", "meta"}
    cols, vals = [], []
    for k, v in fields.items():
        if k not in allowed:
            continue
        cols.append(f"{k}=?")
        vals.append(json.dumps(v) if k == "meta" and not isinstance(v, str) else v)
    cols.append("updated_at=?")
    vals.append(now_iso())
    vals.append(run_id)
    with closing(_conn(home)) as conn:
        conn.execute(f"UPDATE runs SET {', '.join(cols)} WHERE id=?", vals)
        conn.commit()


def get_run(home, run_id: str) -> dict | None:
    with closing(_conn(home)) as conn:
        row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    return dict(row) if row else None


def list_runs(home, source: str | None = None, status: str | None = None) -> list[dict]:
    q = "SELECT * FROM runs"
    where, params = [], []
    if source:
        where.append("source_id=?")
        params.append(source)
    if status:
        where.append("status=?")
        params.append(status)
    if where:
        q += " WHERE " + " AND ".join(where)
    q += " ORDER BY created_at, id"
    with closing(_conn(home)) as conn:
        return [dict(r) for r in conn.execute(q, params).fetchall()]


def add_idea(home, text: str, run_id: str | None = None, source_id: str | None = None) -> None:
    text = (text or "").strip()
    if not text:
        return
    norm = " ".join(sorted(idea_tokens(text)))
    with closing(_conn(home)) as conn:
        conn.execute(
            "INSERT INTO ideas (run_id, source_id, text, norm, created_at) VALUES (?,?,?,?,?)",
            (run_id, source_id, text, norm, now_iso()),
        )
        conn.commit()


def find_similar_ideas(home, text: str, threshold: float = 0.5, exclude_run: str | None = None, limit: int = 5) -> list[dict]:
    text = (text or "").strip()
    if not text:
        return []
    toks = idea_tokens(text)
    out = []
    with closing(_conn(home)) as conn:
        rows = conn.execute("SELECT run_id, source_id, text, norm, created_at FROM ideas").fetchall()
    for r in rows:
        if exclude_run and r["run_id"] == exclude_run:
            continue
        sim = idea_similarity(toks, frozenset(r["norm"].split()))
        if sim >= threshold:
            out.append({"run_id": r["run_id"], "source_id": r["source_id"], "text": r["text"], "similarity": round(sim, 3), "created_at": r["created_at"]})
    out.sort(key=lambda x: -x["similarity"])
    return out[:limit]


def runs_using_unit(home, source_id: str, unit: str, exclude_run: str | None = None) -> list[str]:
    out = []
    with closing(_conn(home)) as conn:
        rows = conn.execute("SELECT id, meta FROM runs WHERE source_id=?", (source_id,)).fetchall()
    for r in rows:
        if exclude_run and r["id"] == exclude_run:
            continue
        try:
            meta = json.loads(r["meta"] or "{}")
        except json.JSONDecodeError:
            continue
        if unit in (meta.get("units") or []):
            out.append(r["id"])
    return out


def add_metric(home, run_id: str, platform: str, at_hours: float | None = None, views: int | None = None, likes: int | None = None, comments: int | None = None, retention=None) -> None:
    with closing(_conn(home)) as conn:
        conn.execute(
            "INSERT INTO metrics (run_id, platform, at_hours, views, likes, comments, retention, fetched_at) VALUES (?,?,?,?,?,?,?,?)",
            (run_id, platform, at_hours, views, likes, comments, json.dumps(retention) if retention is not None else None, now_iso()),
        )
        conn.commit()


def metrics_for(home, run_id: str) -> list[dict]:
    with closing(_conn(home)) as conn:
        rows = conn.execute("SELECT * FROM metrics WHERE run_id=? ORDER BY fetched_at, id", (run_id,)).fetchall()
    return [dict(r) for r in rows]


def all_metrics(home) -> list[dict]:
    with closing(_conn(home)) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM metrics ORDER BY fetched_at, id").fetchall()]


def mark_posted(home, run_id: str, platform: str, url: str, posted_at: str | None = None) -> None:
    ts = posted_at or now_iso()
    with closing(_conn(home)) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO posts (run_id, platform, url, posted_at) VALUES (?,?,?,?)",
            (run_id, platform, url, ts),
        )
        conn.execute("UPDATE runs SET status='posted', updated_at=? WHERE id=?", (now_iso(), run_id))
        conn.commit()


def posts_for(home, run_id: str) -> list[dict]:
    with closing(_conn(home)) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM posts WHERE run_id=?", (run_id,)).fetchall()]


def stats(home) -> dict:
    with closing(_conn(home)) as conn:
        n_src = conn.execute("SELECT COUNT(*) c FROM sources").fetchone()["c"]
        runs = [dict(r) for r in conn.execute("SELECT status, qa_status FROM runs").fetchall()]
        n_metrics = conn.execute("SELECT COUNT(*) c FROM metrics").fetchone()["c"]
        n_posts = conn.execute("SELECT COUNT(*) c FROM posts").fetchone()["c"]
        n_ideas = conn.execute("SELECT COUNT(*) c FROM ideas").fetchone()["c"]
    by_status: dict[str, int] = {}
    for r in runs:
        by_status[r["status"] or "draft"] = by_status.get(r["status"] or "draft", 0) + 1
    return {"sources": n_src, "runs": len(runs), "by_status": by_status, "posts": n_posts, "metrics": n_metrics, "ideas": n_ideas}


def export_markdown(home, out_path=None) -> Path:
    runs = list_runs(home)
    out = Path(out_path) if out_path else Path(home) / "ledger.md"
    lines = [
        "# Clip ledger",
        "",
        f"generated: {now_iso()} | runs: {len(runs)}",
        "",
        "| run | status | qa | source | idea | output |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in runs:
        idea = (r.get("idea") or "").replace("|", "/").replace("\n", " ")[:120]
        lines.append(
            f"| {r['id']} | {r.get('status') or ''} | {r.get('qa_status') or ''} | {r.get('source_id') or ''} | {idea} | {r.get('output') or ''} |"
        )
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out
