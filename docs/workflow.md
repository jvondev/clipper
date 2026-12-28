# Workflow: from a raw video to a QA-checked clip

This is the exact sequence an agent (or a human) runs from the repo root. State defaults to `./.clipper`.

## 0. Check the machine

```bash
clipper doctor
```

Expect `clipper doctor - OK`. If FFmpeg is missing, install a static build and put `ffmpeg.exe` + `ffprobe.exe` on PATH (or in `%LOCALAPPDATA%\clipper\bin`, or `~/.clipper/bin` on Unix).

## 1. Register the source

```bash
clipper ingest D:\footage\podcast-ep12.mp4 --name podcast-ep12
```

```
ingested: src-1a2b3c4d5e (podcast-ep12)
  1920x1080 @ 30.0fps, 01:02:10.0, audio=yes
next: clipper index src-1a2b3c4d5e --asr
```

Campaign kits work the same way: point `ingest` at the provided file. For a URL (only footage you may use), pass the URL and yt-dlp downloads it to `.clipper/cache/downloads/`.

## 2. Index once

```bash
clipper index src-1a2b3c4d5e --asr --model base
# or, if you already have a transcript:
clipper index src-1a2b3c4d5e --transcript words.json
```

This scans speech/silence, loudness per 0.1 s, scene cuts, face positions, and builds transcript units. A 1-hour 1080p source is the slow step (ASR dominates); everything after this is seconds.

## 3. Read the brief

```bash
clipper brief src-1a2b3c4d5e
clipper brief src-1a2b3c4d5e --grep "money" --from 00:05:00 --to 00:20:00
```

Output is a numbered list of units (`u001`, timing, dB, `Q` flag for questions) plus heuristic hook suggestions. The same table is in `.clipper/sources/<src>/transcript.md` for reading with an editor/agent.

## 4. Create the run and write the edit

```bash
clipper new src-1a2b3c4d5e --name skill-not-money --idea "you need a paid skill, not money"
```

This creates `.clipper/runs/r-YYYYMMDD-skill-not-money/edit.json` with an empty `segments` list and prints duplicate-idea warnings if the ledger has something similar.

Edit `edit.json`:

```json
"segments": [
  {"unit": "u004", "role": "hook",    "sfx": [{"at": 0.0, "name": "whoosh", "gain_db": -10}]},
  {"unit": "u009", "role": "premise"},
  {"unit": "u015", "role": "point"},
  {"unit": "u021", "role": "payoff",  "sfx": [{"at": 0.0, "name": "impact", "gain_db": -10}]}
]
```

## 5. Validate

```bash
clipper check r-20261228-skill-not-money
```

Fix errors (`INVALID` lines) until it prints `VALID` with the summary, score and any warnings (mid-word cuts, duplicate idea, reused hook unit, duration outside 12-90 s, first role not hook).

## 6. Render

```bash
clipper render r-20261228-skill-not-money --preview   # optional fast look: 540x960
clipper render r-20261228-skill-not-money             # final 1080x1920 30fps
```

Writes `output.mp4` (already includes captions, SFX, loudness master, fades, crop). Read `render.json` for wall time and size.

## 7. QA

```bash
clipper qa r-20261228-skill-not-money
```

Exit code 0 only when every check passes. JSON at `qa.json`.

## 8. Repair if needed

```bash
clipper repair r-20261228-skill-not-money
```

Auto-fixes mid-word cuts, dead air, crop and loudness; re-renders and re-checks (up to 2 attempts). The original edit is saved to `edit.original.json`.

## 9. Variants (optional)

```bash
clipper variants r-20261228-skill-not-money --hooks u009,u015
clipper render r-20261228-skill-not-money-hook-u009
```

Each variant is a normal run with the chosen unit as the new cold-open hook.

## 10. Track and learn

```bash
clipper ledger list
clipper ledger check --idea "you need a paid skill, not money"
clipper mark r-20261228-skill-not-money posted --platform tiktok --url https://www.tiktok.com/@you/video/123
clipper pull youtube --run r-20261228-skill-not-money --url https://youtube.com/shorts/abc12345678   # needs YOUTUBE_API_KEY
clipper pull auth --client-id ID --client-secret SECRET      # once: Google device-flow login for the Analytics API
clipper pull retention --run r-20261228-skill-not-money --video-id abc12345678
clipper pull csv --run r-20261228-skill-not-money --file metrics.csv
clipper learn report
clipper learn fit
clipper score r-20261228-skill-not-money
clipper ledger export
```

## 11. Batch and MCP

```bash
# index several raw files in one call (same transcript options apply to all except --transcript)
clipper batch index ep01.mp4 ep02.mp4 --asr --model base

# render several runs in parallel workers (1-4)
clipper batch render r-20261228-a r-20261228-b r-20261228-c --workers 2

# optional: expose the same commands as MCP tools over stdio
clipper mcp
```

## One-command checklist for a routine

```bash
clipper doctor && \
clipper ingest "$VIDEO" --name "$NAME" && \
clipper index "$SRC" --asr && \
clipper brief "$SRC" && \
clipper new "$SRC" --name "$NAME" --idea "$IDEA"
# ... agent writes edit.json ...
clipper check "$RUN" && clipper render "$RUN" && clipper qa "$RUN"
```
