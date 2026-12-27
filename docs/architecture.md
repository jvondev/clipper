# Architecture

## One idea

The agent is the editor; `clipper` is the deterministic toolchain. Everything the machine can decide without language understanding (timings, loudness, captions, crop, mixing, checks, repair) lives in code; the one thing that needs judgement (what is the hook, what is the premise, where does it pay off) is a JSON file the agent writes.

## Stages and artifacts

```
state/ (.clipper by default)
├── ledger.db                        SQLite: sources, runs, ideas, posts, metrics
├── scorer.json                      fitted weights from `learn fit` (optional)
├── sfx/                             generated wav pack
├── sources/<src-id>/
│   ├── source.json                  path, sha256, media facts
│   ├── index.json                   speech segments, loudness config, scenes, faces, transcript meta
│   ├── units.json                   units u001.. with start/end/text/words/rms_db/question
│   ├── transcript.md / .txt         compact human/agent readable transcript
│   ├── brief.md                     last `clipper brief` output
│   └── index.summary.json
└── runs/<run-id>/
    ├── edit.json                    INPUT: the agent's edit plan
    ├── brief.md                     copy of the brief at creation time
    ├── edit.resolved.json           normalized timeline after validation
    ├── edit.original.json           backup created by repair
    ├── captions.ass / fonts/        generated captions (libass)
    ├── filter.txt                   generated ffmpeg filter_complex
    ├── filter.inputs.json           input args (seeking/cuts)
    ├── output.mp4 | preview.mp4     the render
    ├── render.json / qa.json        results
    └── variants/ (no; variants are sibling runs)
```

## Index (`clipper index`)

1. **Speech segments** — `ffmpeg -af silencedetect=noise=-35dB:d=0.35`, complement within duration.
2. **Loudness profile** — audio decoded through a pipe to mono 16 kHz s16le, RMS per 0.1 s frame (Python stdlib `array`), used per unit (`rms_db`).
3. **Scene cuts** — keyframe-only `select='gt(scene,0.3)',metadata=print`.
4. **Face positions** — optional OpenCV Haar scan at 0.5 fps; stores `{t, x, y, w, n}` (null x when no face). Falls back silently when cv2 is missing.
5. **Transcript** — one of:
   - `--transcript file.srt|.vtt|.json`: cues or word-level JSON (`{"words":[{w,s,e}]}`),
   - `--asr [--model base] [--language xx]`: local faster-whisper with word timestamps and VAD,
   - none: index works, units stay empty until re-indexed.
6. **Units** — sentences split on `[.?!…]`, pause > 0.9 s, > 14 s span, or > 280 chars; boundaries snapped to speech edges within 0.35 s. Units without word timings get proportional synthesized words at resolve time.

## Edit resolution (`edit.resolve`)

Pure function: `edit.json + units.json + source.json -> resolved timeline`. Collects **all** errors in one pass (unknown unit, end <= start, speed out of range, unknown crop mode/sfx name, etc.) and emits warnings (unknown keys, >90 s segments, clamped ends, missing caption words). Produces per-segment source range, output timeline (`t_start`, `t_end`), timeline word timings, crop settings, SFX events.

## Render (`render.render_run`)

One FFmpeg process, one filter script:

- Each segment is its own input: `-ss <src_start> -t <dur> -i source` (fast seek, frame-accurate with re-encode).
- Video chain per segment: `trim -> setpts/speed -> fps -> scale cover -> crop to target (face/centre/custom/zoom) -> setsar -> yuv420p`.
- Audio chain per segment: `atrim -> asetpts -> atempo -> stereo 48k -> afade in/out 30 ms`.
- `concat=n=N:v=1:a=1`.
- Captions: `ass=filename=captions.ass:fontsdir=fonts` (if enabled); ASS is generated for the exact output canvas (preview or final).
- SFX: each event is an input with `adelay=<ms>|...` + `volume=<gain>dB`, mixed with `amix normalize=0`.
- Music: looped input, trimmed, ducked by `sidechaincompress` keyed by the voice (when `duck=true`).
- Master: `loudnorm=I=<target>:TP=<peak>:LRA=11 -> aresample 48000 -> alimiter`.
- Encode: `libx264 -preset veryfast -crf 20 -pix_fmt yuv420p -r fps`, `aac 192k`, `+faststart`, `-threads 2 -filter_complex_threads 1`, `-t total`.
- Preview: half resolution, fps<=24, `ultrafast`, CRF 30, AAC 128k.

FFmpeg 9 needs `-/filter_complex <file>` (the older `-filter_complex_script` was removed). The renderer writes `filter.txt` and passes it that way.

## QA (`qa.run_qa`) and repair (`repair.repair_run`)

QA loads `edit.resolved.json`, `render.json`, `units.json` and the output file; runs probes (probe summary, `loudnorm print_format=json`, `blackdetect`, `freezedetect`, `silencedetect`, ASS event parse, word-boundary check, crop-face check) and writes `qa.json` with `status` pass/fail and per-check `{name, ok, severity, detail}`.

Repair reads the failed checks and applies the minimum edit to `edit.json`:
- `mid_word_cut` -> move the boundary to the nearest edge of the offending word,
- `dead_air` -> trim the segment to its first/last word (+margin),
- `face_in_frame` -> crop mode `center`,
- `loudness` -> nudge `audio.target_lufs` by the measured error.
It re-renders, re-runs QA, up to `--max-attempts` (default 2). Unfixable failures (black frames, freeze, missing captions) are reported, not hidden.

## Ledger (`ledger.py`)

SQLite with WAL-free simple schema; one connection per call. `ideas.norm` stores sorted idea tokens; `find_similar_ideas` uses Jaccard over stop-word-filtered tokens (default threshold 0.5). `runs.meta` stores `{units, roles, hook, total}` so `runs_using_unit` can warn when the same hook unit was already used.

## Learning (`learn.py`)

`report` groups runs with views by duration bucket, segment-count bucket, caption preset and first-role-is-hook. `fit` computes a shrunk mean per bucket (empirical Bayes, k=2) in `log(views+1)` space and stores lifts to `scorer.json`. `score_features` sums lifts over the global mean -> predicted views; without a fitted scorer it falls back to a documented 0-100 heuristic.

## Deliberate constraints

- **Memory**: no frame buffers in Python; streaming pipes; small sampled face analysis; one FFmpeg process; thread cap 2.
- **Determinism**: same `edit.json` + same source -> same output (procedural SFX with fixed seeds, fixed fonts, fixed presets).
- **Safety**: sources are never modified; edits never delete files; the only writes are under the state home.
- **Offline**: every step works without network except `ingest <url>`, `pull ...` (YouTube APIs) and the optional ASR model download on first use.
