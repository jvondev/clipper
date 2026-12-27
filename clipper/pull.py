"""Pull performance data into the ledger: YouTube stats/retention API, or a manual CSV."""

from __future__ import annotations

import csv
import json
import os
import re
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import ledger

YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})")


class PullError(RuntimeError):
    pass


def parse_youtube_id(url: str) -> str | None:
    if not url:
        return None
    m = YT_ID_RE.search(url)
    return m.group(1) if m else None


def _http_get_json(url: str, headers: dict | None = None, timeout: int = 30) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "clipper/0.1", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def hours_since_posted(home, run_id: str) -> float | None:
    posts = ledger.posts_for(home, run_id)
    if not posts:
        return None
    best = None
    for p in posts:
        try:
            t = datetime.strptime(p["posted_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        except (ValueError, TypeError):
            continue
        h = (datetime.now(UTC) - t).total_seconds() / 3600.0
        if best is None or h > best:
            best = h
    return round(best, 1) if best is not None else None


def pull_youtube(home, run_id: str, *, url: str | None = None, video_id: str | None = None, api_key: str | None = None) -> dict:
    key = api_key or os.environ.get("YOUTUBE_API_KEY")
    if not key:
        raise PullError("YOUTUBE_API_KEY is not set. Set it in the environment (free key from Google Cloud console, YouTube Data API v3 enabled).")
    vid = video_id or parse_youtube_id(url or "")
    if not vid:
        raise PullError("could not find a YouTube video id in the URL")
    data = _http_get_json(f"https://www.googleapis.com/youtube/v3/videos?part=statistics,snippet&id={vid}&key={urllib.parse.quote(key)}")
    items = data.get("items") or []
    if not items:
        raise PullError(f"YouTube returned no video for id {vid}")
    st = items[0].get("statistics") or {}
    views = int(st.get("viewCount", 0))
    likes = int(st["likeCount"]) if st.get("likeCount") is not None else None
    comments = int(st["commentCount"]) if st.get("commentCount") is not None else None
    at_hours = hours_since_posted(home, run_id)
    ledger.add_metric(home, run_id, "youtube", at_hours=at_hours, views=views, likes=likes, comments=comments)
    return {"run": run_id, "video_id": vid, "views": views, "likes": likes, "comments": comments, "at_hours": at_hours}


def pull_retention(home, run_id: str, *, video_id: str, token: str | None = None, start_date: str | None = None, end_date: str | None = None) -> dict:
    tok = token or os.environ.get("YOUTUBE_OAUTH_TOKEN")
    if not tok:
        raise PullError("YOUTUBE_OAUTH_TOKEN is not set. It needs the YouTube Analytics read scope for your own channel (OAuth playgroup).")
    end = end_date or datetime.now(UTC).strftime("%Y-%m-%d")
    start = start_date or (datetime.now(UTC) - timedelta(days=90)).strftime("%Y-%m-%d")
    params = urllib.parse.urlencode(
        {
            "ids": "channel==MINE",
            "startDate": start,
            "endDate": end,
            "metrics": "audienceWatchRatio,relativeRetentionPerformance",
            "dimensions": "elapsedVideoTimeRatio",
            "filters": f"video=={video_id}",
        }
    )
    data = _http_get_json("https://youtubeanalytics.googleapis.com/v2/reports?" + params, headers={"Authorization": f"Bearer {tok}"})
    rows = data.get("rows") or []
    curve = [{"elapsed": r[0], "watch_ratio": r[1], "relative": r[2] if len(r) > 2 else None} for r in rows]
    if curve:
        ledger.add_metric(home, run_id, "youtube_retention", at_hours=None, views=None, retention=curve)
    return {"run": run_id, "video_id": video_id, "points": len(curve), "curve": curve}


def pull_csv(home, run_id: str, path) -> dict:
    p = Path(path)
    if not p.exists():
        raise PullError(f"CSV not found: {p}")
    added, skipped = 0, []
    with p.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        cols = {c.strip().lower() for c in (reader.fieldnames or [])}
        if "views" not in cols:
            raise PullError("CSV needs at least a 'views' column (optional: platform, at_hours, likes, comments)")
        for i, row in enumerate(reader, 2):
            row = {str(k).strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k}
            try:
                views = int(float(row["views"])) if row.get("views") not in (None, "") else None
                at_hours = float(row["at_hours"]) if row.get("at_hours") not in (None, "") else None
                likes = int(float(row["likes"])) if row.get("likes") not in (None, "") else None
                comments = int(float(row["comments"])) if row.get("comments") not in (None, "") else None
            except (TypeError, ValueError):
                skipped.append(f"line {i}: bad number")
                continue
            if views is None and at_hours is None:
                skipped.append(f"line {i}: no views/at_hours")
                continue
            ledger.add_metric(home, run_id, row.get("platform") or "csv", at_hours=at_hours, views=views, likes=likes, comments=comments)
            added += 1
    return {"run": run_id, "added": added, "skipped": skipped}
