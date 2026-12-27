---
name: clipper
description: Turn a long video into a QA-checked vertical clip using the local `clipper` CLI (agent decides the edit, tool renders and checks). Use when asked to make a short/clip from a video, or to continue a clipping run.
---

# clipper skill

`clipper` is a local CLI in this repo. You are the editor; the tool is deterministic (no LLM inside). Read `AGENTS.md` for the full playbook.

## When to use

- The user gives a video file (or a campaign kit file) and wants a 9:16 short/clip.
- The user asks to pick up an existing clip run, make variants, check QA, or look at the ledger.

## Commands

```bash
clipper doctor
clipper ingest <file> --name <slug>
clipper index <source> --asr                 # or --transcript file.srt|json
clipper brief <source>                       # units u001... + hook suggestions
clipper new <source> --name <slug> --idea "one-line idea"
#   then edit .clipper/runs/<run>/edit.json (segments: unit, role, sfx)
clipper check <run>
clipper render <run> [--preview]
clipper qa <run>
clipper repair <run>
clipper variants <run> --hooks u012,u015
clipper batch render <run1> <run2> --workers 2
clipper ledger list | show <run> | check --idea "..." | stats | export
clipper pull auth --client-id ID --client-secret SECRET   # once, for retention data
clipper mcp                                               # MCP stdio server (optional)
```

All commands accept `--json` for machine-readable output and `--home <dir>` to change the state directory.

## Edit rules (short version)

1. Segment 1 is the hook line (`"role": "hook"`), no intro.
2. Then premise, point(s), payoff — use unit ids from `brief`/`transcript.md`.
3. Total 20-55 s; cut at sentence boundaries (no mid-word cuts).
4. Captions on (preset `bold`), one `whoosh` at the opening cut, `impact` on the payoff.
5. Pass `--idea`; read duplicate warnings from `new`/`check`/`ledger check`.
6. Finish only when `clipper qa <run>` exits 0 (or `clipper repair <run>` fixes it).

## Report format

Run id, output path, duration, QA status, ledger status.
