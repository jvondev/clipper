# Changelog

## 0.1.0 - 2026-12-28

First complete release of the local, agent-driven clipping pipeline.

### Added

- **ingest** — register local files or URLs (yt-dlp), ffprobe metadata, sha256 ids.
- **index** — speech/silence segments (silencedetect), streamed loudness profile, keyframe scene cuts, optional OpenCV face positions, transcripts from SRT/VTT/JSON or local faster-whisper ASR; unit builder (`u001...`) with sentence/pause/span splitting and speech-boundary snapping; `transcript.md` / `.txt`.
- **brief** — compact unit list with timing, dB, question flag, filters and heuristic hook suggestions.
- **new / check** — run directories, default `edit.json`, full schema validation with all errors collected, warnings (mid-word cuts, duplicate ideas, reused hooks, duration), heuristic/learned score.
- **render** — single-process FFmpeg filter graph: per-segment fast-seek inputs, speed, face/centre/custom 9:16 crop with zoom, ASS word-highlight captions (Anton/Archivo Black), procedural CC0 SFX, optional music bed with sidechain ducking, loudness normalisation, 30 ms fades, H.264/AAC, preview mode.
- **qa** — 10 deterministic checks (video/audio spec, duration, loudness/true peak, black frames, freeze, dead air, mid-word cuts, face-in-frame, caption events); `qa.json`; exit codes.
- **repair** — auto-fix for mid-word cuts, dead air, crop and loudness with backup, re-render and re-check.
- **variants** — clone a run with different opening hook units.
- **ledger** — SQLite record of sources, runs, ideas (Jaccard similarity duplicate check), posts and metrics; list/show/check/stats/export.
- **pull / mark / learn** — YouTube statistics and retention-curve pull (API key / OAuth token), CSV import, `report`, empirical-Bayes `fit` -> `scorer.json`, `score`.
- **doctor** — ffmpeg/ffprobe, required filters and encoders, fonts, disk, RAM, optional deps.
- **docs** — README, AGENTS.md, SKILL.md, docs/architecture.md, docs/edit-format.md, docs/workflow.md; synthetic sample generator; CI workflow (ruff + pytest).
- Tests: unit tests plus an end-to-end CLI test (preview + final render, QA, repair, variants, ledger, pull csv, learn) on a generated sample.

### Known limits

- No MCP server (the CLI + JSON is the agent interface).
- No trained retention model yet; `learn` is a shrunk group-mean scorer until real posted clips exist.
- Platform retention data is only available for an owned YouTube channel.
