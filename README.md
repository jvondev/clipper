# clipper

A local, agent-driven video clipping pipeline. One JSON edit plan goes in; one QA-checked vertical clip comes out.

- **Your coding agent decides, clipper executes.** No LLM calls inside the tool. The agent reads a compact brief and writes `edit.json`; clipper does everything deterministic — cut, crop, captions, sound effects, loudness, render, QA, repair, ledger.
- **Low RAM by design.** FFmpeg streams through one process; Python never loads frames. Built and tested on a 6-core laptop with ~1.5 GB free RAM.
- **The edit is data.** `edit.json` is validated, diffable, re-renderable, and variant-friendly. A cut list is a file, not a timeline app.
- **Nothing ships unverified.** Every render goes through a deterministic QA gate; fixable failures are auto-repaired and re-checked.
- **The ledger remembers.** SQLite tracks sources, runs, ideas (for duplicate detection), posts, and performance.

## Pipeline

```
ingest -> index -> brief -> new/edit.json -> check -> render -> qa -> (repair) -> post -> pull -> learn
```

| Stage | Command | What happens |
| --- | --- | --- |
| ingest | `clipper ingest video.mp4 --name my-video` | Registers a local file (or URL via yt-dlp), ffprobe metadata, sha256, source id `src-xxxxxxxxxx` |
| index | `clipper index <source> --asr` (or `--transcript words.json`) | Speech/silence segments, loudness profile, scene cuts, face positions (OpenCV, optional), transcript → numbered units `u001...` in `transcript.md` |
| brief | `clipper brief <source>` | Compact transcript with unit ids, timing, dB, question flags + heuristic hook suggestions |
| new | `clipper new <source> --name idea-slug --idea "one line"` | Creates `runs/<run>/edit.json` + `brief.md`; warns on duplicate ideas from the ledger |
| check | `clipper check <run>` | Validates `edit.json`: unknown units, bad ranges, speed/crop limits, mid-word cuts, duplicate ideas, reused hooks, score |
| render | `clipper render <run>` (or `--preview`) | FFmpeg: frame-accurate cuts, 9:16 crop with face tracking, ASS captions, SFX, loudness norm, optional music ducking |
| qa | `clipper qa <run>` | 10 deterministic checks; writes `qa.json`; exit code 1 on fail |
| repair | `clipper repair <run>` | Snaps mid-word cuts, trims dead air, fixes crop/loudness, re-renders and re-checks (max 2 attempts) |
| variants | `clipper variants <run> --hooks u012,u015` | Creates variant runs with different opening hook units |
| ledger | `clipper ledger list|show|check|stats|export` | Track processed sources, runs, ideas, posts, metrics; duplicate-idea lookup |
| pull | `clipper pull youtube|retention|csv` | Pull views/likes/comments (YouTube Data API), retention curve (YouTube Analytics API), or import a CSV |
| learn | `clipper learn report|fit`, `clipper score <run>` | Aggregate metrics by edit feature; fit shrunk weights to `scorer.json`; score edits |

## Requirements

- Python 3.11+
- FFmpeg 7+ and ffprobe (tested with FFmpeg 9.1 essentials: libx264, aac, libass/loudnorm/sidechaincompress/blackdetect/freezedetect). On Windows a static build works; put `ffmpeg.exe` + `ffprobe.exe` on PATH or under `%LOCALAPPDATA%\clipper\bin`.
- No Python dependencies for the core pipeline.
- Optional: `faster-whisper` (`[asr]`) for local transcription without a transcript file; `opencv-python-headless` + `numpy` (`[vision]`) for face-tracked crop; `yt-dlp` for URL ingest.

## Install

```bash
pip install -e .                 # core
pip install -e ".[asr,vision]"   # optional extras
clipper doctor
```

State lives in `./.clipper` by default (or `--home`, or `$CLIPPER_HOME`). Add `.clipper/` to `.gitignore` in your workspace.

## Quickstart

```bash
clipper ingest my-long-video.mp4 --name podcast-ep12
clipper index src-1a2b3c4d5e --asr --model small      # or --transcript words.json
clipper brief src-1a2b3c4d5e
clipper new src-1a2b3c4d5e --name skill-not-money --idea "you need a paid skill, not money"
#   -> edit .clipper/runs/<run>/edit.json (see below and docs/edit-format.md)
clipper check r-20261228-skill-not-money
clipper render r-20261228-skill-not-money
clipper qa r-20261228-skill-not-money
clipper mark r-20261228-skill-not-money posted --platform tiktok --url https://...
clipper pull youtube --run r-20261228-skill-not-money --url https://youtube.com/shorts/...
clipper learn fit
```

### Example `edit.json`

```json
{
  "version": 1,
  "source": "src-1a2b3c4d5e",
  "title": "Skill beats money",
  "idea": "you need a paid skill, not money",
  "format": "vertical",
  "fps": 30,
  "captions": {"enabled": true, "preset": "bold"},
  "crop": {"mode": "auto", "zoom": 1.0},
  "audio": {"target_lufs": -14.0, "true_peak": -1.0, "fade_ms": 30},
  "music": null,
  "segments": [
    {"unit": "u001", "role": "hook", "sfx": [{"at": 0.0, "name": "whoosh", "gain_db": -10}]},
    {"unit": "u004", "role": "premise"},
    {"unit": "u009", "role": "point", "speed": 1.0},
    {"unit": "u012", "role": "payoff", "sfx": [{"at": 0.0, "name": "impact", "gain_db": -10}]}
  ]
}
```

Segments are played in order. Each references a transcript `unit` or explicit source seconds (`start`/`end`). Roles are labels for the agent and the ledger; suggested: `hook`, `tease`, `premise`, `point`, `payoff`, `callback`, `cta`. Full reference: [docs/edit-format.md](docs/edit-format.md).

## QA gate

Each render is checked (results in `qa.json`):

| Check | Fails when |
| --- | --- |
| `video_spec` | resolution/fps/codec differ from the plan |
| `audio_spec` | missing audio, not AAC stereo |
| `duration` | output differs from planned duration by > 0.6 s |
| `loudness` | integrated loudness off target by > 2 LU, or true peak too high |
| `black_frames` | black interval > 0.3 s |
| `freeze` | frozen interval >= 1.5 s |
| `dead_air` | silence >= 1.6 s (at -45 dB) |
| `mid_word_cut` | a segment boundary lands inside a spoken word (word-level timings) |
| `face_in_frame` | the crop misses the main face (when face data exists) |
| `captions` | no caption events, or an event outside the clip, or shorter than 40 ms |

`clipper repair <run>` handles the fixable ones automatically: snaps cut boundaries to the nearest word edge, trims leading/trailing silence, resets a bad crop to centre, adjusts loudness target, then re-renders and re-checks. The original plan is kept as `edit.original.json`.

## Captions and sound

- **Presets** (`clipper/captions.json` → `bold`, `clean`, `top`): Anton / Archivo Black (OFL fonts bundled), word-by-word highlight with pop-in, sized per canvas. Captions are ASS subtitles burned by libass — no browser, no cloud.
- **SFX** are synthesized locally (CC0, stdlib only): `whoosh`, `pop`, `impact`, `riser`, `ding`, `click`. Place them per segment (`"sfx": [{"at": 0.0, "name": "whoosh", "gain_db": -10}]`) or on the timeline (`"sfx"` top-level).
- **Audio chain**: 30 ms fades at cut boundaries, loudness normalisation (`target_lufs`, `true_peak`), limiter, optional music bed with sidechain ducking under the voice.

## Low-RAM notes

- FFmpeg runs once per render with per-segment fast seeks (`-ss/-t` inputs) and a single filter script (`-/filter_complex filter.txt`).
- Threads default to 2 (`--threads N` or `CLIPPER_THREADS`). `-filter_complex_threads 1`.
- Audio analysis is streamed as mono 16 kHz s16le in 0.1 s frames; ASR runs in the optional faster-whisper process; face scan samples frames (0.5 fps) and works on 640 px copies.
- `--preview` renders at half resolution with `ultrafast`/CRF 30 for fast checks; final defaults to `veryfast`/CRF 20 (`CLIPPER_VPRESET`, `CLIPPER_VCRF` override).

## Ledger

`.clipper/ledger.db` (SQLite):

- `sources`, `runs`, `ideas` (normalised fingerprints → similarity lookup), `posts`, `metrics`.
- `clipper ledger check --idea "..."` → lists prior runs with similar ideas.
- `clipper ledger list` / `show <run>` / `stats` / `export` (Markdown to `.clipper/ledger.md`).

## Pull and learn

- `pull youtube --run RUN --url ...` needs `YOUTUBE_API_KEY` (YouTube Data API v3).
- `pull retention --run RUN --video-id ID` needs `YOUTUBE_OAUTH_TOKEN` with YouTube Analytics read scope for your own channel (returns `audienceWatchRatio` + `relativeRetentionPerformance` by `elapsedVideoTimeRatio`).
- `pull csv --run RUN --file metrics.csv` accepts `platform,at_hours,views,likes,comments`.
- `learn fit` computes empirical-Bayes shrunk log-view lifts per feature bucket and writes `scorer.json`; `clipper score` then reports predicted views (falls back to a transparent heuristic with no data).

## Layout

```
clipper/            package (cli, edit, render, captions, qa, repair, index, ledger, pull, learn, variants, doctor...)
clipper/data/       caption presets + OFL fonts
scripts/make_sample.py   synthetic 14 s test video/transcript generator
tests/              unit tests + end-to-end CLI test (needs ffmpeg)
docs/               architecture, edit format, workflow
AGENTS.md           playbook for a coding agent working in this repo
.clipper/           runtime state (gitignored)
```

## Known limits

- No MCP server yet; the agent interface is the CLI + JSON (`--json` on every command) + `AGENTS.md`.
- Retention metrics exist only for a YouTube channel you own; TikTok/Instagram use view counts as proxy.
- Downloading YouTube videos via yt-dlp breaks YouTube's ToS — use campaign-supplied footage or content you are allowed to use.
- Captions support one active track; no manual timeline GUI.
- `learn` is a simple group-mean model, not a trained sequence model; it needs real posted clips before it beats the heuristic.

## License

MIT. Bundled fonts: Anton, Archivo Black (SIL Open Font License, see `clipper/data/fonts/*-OFL.txt`).
