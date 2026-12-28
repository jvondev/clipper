"""Pull performance data into the ledger: YouTube stats/retention API, OAuth device flow, or CSV."""

from __future__ import annotations

import csv
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import ledger
from .util import read_json, write_json

YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})")
DEVICE_CODE_URL = "https://oauth2.googleapis.com/device/code"
TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_SCOPES = "https://www.googleapis.com/auth/yt-analytics.readonly https://www.googleapis.com/auth/youtube.readonly"


class PullError(RuntimeError):
    pass


def parse_youtube_id(url: str) -> str | None:
    if not url:
        return None
    m = YT_ID_RE.search(url)
    return m.group(1) if m else None


def _http_get_json(url: str, headers: dict | None = None, timeout: int = 30) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "clipper/0.2", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8")[:300]
        except Exception:
            pass
        raise PullError(f"HTTP {exc.code} from {url.split('?')[0]} {detail}".strip()) from exc
    except urllib.error.URLError as exc:
        raise PullError(f"network error: {exc.reason}") from exc


def _http_post_form(url: str, data: dict, timeout: int = 30) -> dict:
    """POST application/x-www-form-urlencoded; returns parsed JSON even on HTTP errors."""
    body = urllib.parse.urlencode({k: v for k, v in data.items() if v is not None}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"User-Agent": "clipper/0.2", "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8"))
        except Exception as exc2:
            raise PullError(f"HTTP {exc.code} from {url}") from exc2
    except urllib.error.URLError as exc:
        raise PullError(f"network error: {exc.reason}") from exc


def token_path(home) -> Path:
    return Path(home) / "youtube_token.json"


def save_token(home, tok: dict, client_id: str | None = None, client_secret: str | None = None) -> dict:
    doc = {
        "access_token": tok["access_token"],
        "refresh_token": tok.get("refresh_token"),
        "client_id": client_id,
        "client_secret": client_secret,
        "expires_at": time.time() + float(tok.get("expires_in", 3600)),
        "scope": tok.get("scope"),
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    write_json(token_path(home), doc)
    return doc


def load_valid_token(home) -> str | None:
    """Access token from $YOUTUBE_OAUTH_TOKEN, or the saved token file, refreshing it when expired."""
    env = os.environ.get("YOUTUBE_OAUTH_TOKEN")
    if env:
        return env
    p = token_path(home)
    if not p.exists():
        return None
    try:
        doc = read_json(p)
    except Exception:
        return None
    if doc.get("access_token") and float(doc.get("expires_at") or 0) - 60 > time.time():
        return doc["access_token"]
    if doc.get("refresh_token") and doc.get("client_id"):
        r = _http_post_form(
            TOKEN_URL,
            {
                "client_id": doc["client_id"],
                "client_secret": doc.get("client_secret"),
                "refresh_token": doc["refresh_token"],
                "grant_type": "refresh_token",
            },
        )
        if "access_token" in r:
            doc["access_token"] = r["access_token"]
            doc["expires_at"] = time.time() + float(r.get("expires_in", 3600))
            if r.get("refresh_token"):
                doc["refresh_token"] = r["refresh_token"]
            write_json(p, doc)
            return doc["access_token"]
        raise PullError("refreshing the YouTube token failed: " + str(r.get("error") or r)[:200])
    return None


def youtube_auth(home, client_id: str, client_secret: str | None = None, *, sleep=time.sleep, timeout_s: int = 900, log=print) -> dict:
    """Google OAuth device flow for a 'TVs and Limited Input devices' client. Saves the token file."""
    if not client_id:
        raise PullError("client_id is required (Google Cloud OAuth client of type 'TVs and Limited Input devices')")
    r = _http_post_form(DEVICE_CODE_URL, {"client_id": client_id, "scope": YOUTUBE_SCOPES})
    if "device_code" not in r:
        raise PullError("device authorization failed: " + str(r.get("error_description") or r.get("error") or r)[:300])
    url = r.get("verification_url") or r.get("verification_uri")
    log(f"Open {url} and enter code: {r['user_code']}")
    interval = float(r.get("interval", 5))
    deadline = time.time() + min(float(r.get("expires_in", 1800)), float(timeout_s))
    while time.time() < deadline:
        sleep(interval)
        t = _http_post_form(
            TOKEN_URL,
            {
                "client_id": client_id,
                "client_secret": client_secret,
                "device_code": r["device_code"],
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            },
        )
        if "access_token" in t:
            save_token(home, t, client_id=client_id, client_secret=client_secret)
            return {"ok": True, "scope": t.get("scope"), "has_refresh_token": bool(t.get("refresh_token")), "token_file": str(token_path(home))}
        err = t.get("error")
        if err == "authorization_pending":
            continue
        if err == "slow_down":
            interval += 5
            continue
        raise PullError("device authorization failed: " + str(err or t)[:300])
    raise PullError("device authorization timed out")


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
    tok = token or load_valid_token(home)
    if not tok:
        raise PullError(
            "no YouTube OAuth token. Run `clipper pull auth --client-id <id> --client-secret <secret>` once, or set YOUTUBE_OAUTH_TOKEN."
        )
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
