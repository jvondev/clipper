"""MCP (Model Context Protocol) stdio server: exposes clipper commands as JSON-RPC tools.

Wire format: one JSON-RPC 2.0 message per line on stdin/stdout (the MCP stdio transport).
Every tool call shells back into the clipper CLI with --json and returns its JSON as text,
so the tool layer stays dumb and the CLI remains the single source of behaviour.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path

from . import __version__

PROTOCOL_VERSION = "2024-11-05"


def _schema(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties, "required": required or [], "additionalProperties": True}


_S = {"type": "string"}
_B = {"type": "boolean"}
_N = {"type": "integer"}

TOOLS: list[dict] = [
    {
        "name": "clipper_doctor",
        "description": "Check ffmpeg/ffprobe, filters, fonts, disk, RAM, optional deps. Call first.",
        "inputSchema": _schema({}),
    },
    {
        "name": "clipper_ingest",
        "description": "Register a local video file or URL as a source. Returns the source id (src-...).",
        "inputSchema": _schema({"target": _S, "name": _S, "title": _S}, ["target"]),
    },
    {
        "name": "clipper_index",
        "description": "Index a source: speech/silence, loudness, scene cuts, faces, transcript units u001... Use --asr for local speech-to-text or transcript for an existing .srt/.vtt/.json.",
        "inputSchema": _schema({"source": _S, "asr": _B, "model": _S, "language": _S, "transcript": _S, "no_faces": _B, "no_scenes": _B}, ["source"]),
    },
    {
        "name": "clipper_brief",
        "description": "Return the transcript units (ids, times, text, dB) and hook suggestions for an indexed source. Read this before writing an edit.",
        "inputSchema": _schema({"source": _S, "grep": _S, "from": _S, "to": _S, "limit": _N}, ["source"]),
    },
    {
        "name": "clipper_new",
        "description": "Create a run directory for a source with an empty edit.json and brief.md. Pass a one-line idea for duplicate detection.",
        "inputSchema": _schema({"source": _S, "name": _S, "idea": _S, "title": _S}, ["source", "name"]),
    },
    {
        "name": "clipper_check",
        "description": "Validate a run's edit.json. Returns ok/errors/warnings/score. Run after editing.",
        "inputSchema": _schema({"run": _S}, ["run"]),
    },
    {
        "name": "clipper_render",
        "description": "Render a run to mp4 (preview for fast half-size check, default final 1080x1920). Cached beat masters make variants fast.",
        "inputSchema": _schema({"run": _S, "preview": _B, "no_cache": _B, "threads": _N}, ["run"]),
    },
    {
        "name": "clipper_qa",
        "description": "Run the 10 deterministic QA checks on a rendered run. isError=true when QA fails.",
        "inputSchema": _schema({"run": _S}, ["run"]),
    },
    {
        "name": "clipper_repair",
        "description": "Auto-fix repairable QA failures (mid-word cuts, dead air, crop, loudness), re-render and re-check.",
        "inputSchema": _schema({"run": _S, "max_attempts": _N}, ["run"]),
    },
    {
        "name": "clipper_variants",
        "description": "Create variant runs with a different opening hook unit (comma separated unit ids).",
        "inputSchema": _schema({"run": _S, "hooks": _S, "max": _N}, ["run", "hooks"]),
    },
    {
        "name": "clipper_score",
        "description": "Score an edit (heuristic or learned from real metrics).",
        "inputSchema": _schema({"run": _S}, ["run"]),
    },
    {
        "name": "clipper_ledger_list",
        "description": "List runs in the SQLite ledger (processed sources, status, ideas).",
        "inputSchema": _schema({"source": _S, "status": _S}),
    },
    {
        "name": "clipper_ledger_check_idea",
        "description": "Check whether an idea was already used (fuzzy duplicate detection against the ledger).",
        "inputSchema": _schema({"idea": _S}, ["idea"]),
    },
    {
        "name": "clipper_batch_render",
        "description": "Render several runs in parallel workers (`runs` is a list of run ids).",
        "inputSchema": _schema({"runs": {"type": "array", "items": _S}, "workers": _N, "preview": _B}, ["runs"]),
    },
]

_TOOL_ARGS = {
    "clipper_doctor": ("doctor", []),
    "clipper_ingest": ("ingest", ["target"]),
    "clipper_index": ("index", ["source"]),
    "clipper_brief": ("brief", ["source"]),
    "clipper_new": ("new", ["source"]),
    "clipper_check": ("check", []),
    "clipper_render": ("render", []),
    "clipper_qa": ("qa", []),
    "clipper_repair": ("repair", []),
    "clipper_variants": ("variants", []),
    "clipper_score": ("score", []),
    "clipper_ledger_list": ("ledger", []),
    "clipper_ledger_check_idea": ("ledger", []),
    "clipper_batch_render": ("batch", []),
}


def tool_argv(name: str, a: dict) -> list[str] | None:
    """Translate MCP tool arguments into clipper CLI argv (without --home/--json)."""
    a = a or {}
    if name == "clipper_doctor":
        return ["doctor"]
    if name == "clipper_ingest":
        argv = ["ingest", str(a["target"])]
        if a.get("name"):
            argv += ["--name", str(a["name"])]
        if a.get("title"):
            argv += ["--title", str(a["title"])]
        return argv
    if name == "clipper_index":
        argv = ["index", str(a["source"])]
        if a.get("asr"):
            argv.append("--asr")
        if a.get("model"):
            argv += ["--model", str(a["model"])]
        if a.get("language"):
            argv += ["--language", str(a["language"])]
        if a.get("transcript"):
            argv += ["--transcript", str(a["transcript"])]
        if a.get("no_faces"):
            argv.append("--no-faces")
        if a.get("no_scenes"):
            argv.append("--no-scenes")
        return argv
    if name == "clipper_brief":
        argv = ["brief", str(a["source"])]
        if a.get("grep"):
            argv += ["--grep", str(a["grep"])]
        if a.get("from"):
            argv += ["--from", str(a["from"])]
        if a.get("to"):
            argv += ["--to", str(a["to"])]
        if a.get("limit"):
            argv += ["--limit", str(a["limit"])]
        return argv
    if name == "clipper_new":
        argv = ["new", str(a["source"]), "--name", str(a["name"])]
        if a.get("idea") is not None:
            argv += ["--idea", str(a["idea"])]
        if a.get("title"):
            argv += ["--title", str(a["title"])]
        return argv
    if name == "clipper_check":
        return ["check", str(a["run"])]
    if name == "clipper_render":
        argv = ["render", str(a["run"])]
        if a.get("preview"):
            argv.append("--preview")
        if a.get("no_cache"):
            argv.append("--no-cache")
        if a.get("threads"):
            argv += ["--threads", str(a["threads"])]
        return argv
    if name == "clipper_qa":
        return ["qa", str(a["run"])]
    if name == "clipper_repair":
        argv = ["repair", str(a["run"])]
        if a.get("max_attempts"):
            argv += ["--max-attempts", str(a["max_attempts"])]
        return argv
    if name == "clipper_variants":
        argv = ["variants", str(a["run"]), "--hooks", str(a["hooks"])]
        if a.get("max"):
            argv += ["--max", str(a["max"])]
        return argv
    if name == "clipper_score":
        return ["score", str(a["run"])]
    if name == "clipper_ledger_list":
        argv = ["ledger", "list"]
        if a.get("source"):
            argv += ["--source", str(a["source"])]
        if a.get("status"):
            argv += ["--status", str(a["status"])]
        return argv
    if name == "clipper_ledger_check_idea":
        return ["ledger", "check", "--idea", str(a["idea"])]
    if name == "clipper_batch_render":
        runs = a.get("runs") or []
        if isinstance(runs, str):
            runs = [runs]
        argv = ["batch", "render", *[str(r) for r in runs]]
        if a.get("workers"):
            argv += ["--workers", str(a["workers"])]
        if a.get("preview"):
            argv.append("--preview")
        return argv
    return None


def _run_cli(home: Path, argv: list[str]) -> tuple[int, dict]:
    from . import cli as cli_mod

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli_mod.main(["--home", str(home), "--json", *argv])
    out = buf.getvalue().strip()
    try:
        data = json.loads(out) if out else {}
    except json.JSONDecodeError:
        data = {"raw": out}
    return rc, data if isinstance(data, (dict, list)) else {"value": data}


def call_tool(home: Path, name: str, arguments: dict) -> dict:
    argv = tool_argv(name, arguments)
    if argv is None:
        return {"content": [{"type": "text", "text": json.dumps({"error": f"unknown tool: {name}"})}], "isError": True}
    rc, data = _run_cli(Path(home), argv)
    return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}], "isError": rc != 0}


def handle_message(home: Path, msg: dict) -> dict | None:
    """Return a JSON-RPC response dict, or None for notifications."""
    mid = msg.get("id")
    method = msg.get("method") or ""
    if method.startswith("notifications/"):
        return None
    if method == "initialize":
        result = {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "clipper", "version": __version__},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        params = msg.get("params") or {}
        result = call_tool(home, str(params.get("name") or ""), params.get("arguments") or {})
    else:
        if mid is None:
            return None
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    if mid is None:
        return None
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def serve(home, stdin=None, stdout=None) -> int:
    """Line-delimited JSON-RPC loop (MCP stdio transport). Runs until stdin closes."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    home_path = Path(home)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(msg, dict):
            continue
        resp = handle_message(home_path, msg)
        if resp is not None:
            stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0
