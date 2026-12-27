"""MCP stdio server test: JSON-RPC handshake, tool list, tool call, unknown tool."""

from __future__ import annotations

import json
import subprocess
import sys


def test_mcp_stdio(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "clipper_ledger_list", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "clipper_ledger_check_idea", "arguments": {"idea": "make money with a skill"}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "nope", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 6, "method": "bogus/method"},
        {"jsonrpc": "2.0", "id": 7, "method": "ping"},
    ]
    inp = "\n".join(json.dumps(m) for m in msgs) + "\n"
    proc = subprocess.run([sys.executable, "-m", "clipper", "mcp", "--home", str(home)], input=inp, capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stderr[-800:]
    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 7  # the notification gets no reply
    by_id = {r["id"]: r for r in lines}

    init = by_id[1]["result"]
    assert init["serverInfo"]["name"] == "clipper" and "tools" in init["capabilities"]

    tools = by_id[2]["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"clipper_doctor", "clipper_ingest", "clipper_index", "clipper_brief", "clipper_new", "clipper_check", "clipper_render", "clipper_qa", "clipper_repair", "clipper_variants", "clipper_score", "clipper_ledger_list", "clipper_ledger_check_idea", "clipper_batch_render"} <= names
    for t in tools:
        assert t["description"] and t["inputSchema"]["type"] == "object"

    call = by_id[3]["result"]
    assert call["isError"] is False
    data = json.loads(call["content"][0]["text"])
    assert isinstance(data, list)

    check = by_id[4]["result"]
    assert check["isError"] is False
    cdata = json.loads(check["content"][0]["text"])
    assert cdata["duplicate"] is False and cdata["matches"] == []

    assert by_id[5]["result"]["isError"] is True
    assert by_id[6]["error"]["code"] == -32601
    assert by_id[7]["result"] == {}


def test_tool_argv_mapping():
    from clipper.mcp import tool_argv

    assert tool_argv("clipper_doctor", {}) == ["doctor"]
    assert tool_argv("clipper_render", {"run": "r-1", "preview": True, "no_cache": True}) == ["render", "r-1", "--preview", "--no-cache"]
    assert tool_argv("clipper_ledger_check_idea", {"idea": "x"}) == ["ledger", "check", "--idea", "x"]
    assert tool_argv("clipper_batch_render", {"runs": ["r-1", "r-2"], "workers": 2}) == ["batch", "render", "r-1", "r-2", "--workers", "2"]
    assert tool_argv("clipper_index", {"source": "src-1", "asr": True, "model": "tiny"}) == ["index", "src-1", "--asr", "--model", "tiny"]
    assert tool_argv("nope", {}) is None
