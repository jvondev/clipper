# AGENTS.md — how a coding agent makes a clip in this repo

You are the editor. `clipper` is the deterministic tool. There is no LLM inside `clipper`; you read the transcript, choose the cut, write `edit.json`, and run the commands.

Work from the repo root. State lives in `.clipper/` (or `--home <dir>`). Always finish with `clipper qa` passing, then report the output path.

## Rules of a good clip

1. **One idea per clip.** The opening line is the strongest claim, question or number in the source.
2. **Hook first (0-2 s).** Segment 1 is the hook line with `"role": "hook"`. No intro, no context.
3. **Then the premise, then the payoff.** Order beats as: hook -> premise -> point(s) -> payoff/callback. A second "open loop" (tease) can sit between premise and payoff.
4. **Cut at idea boundaries, not mid-sentence.** Use unit ids from `transcript.md`. If you must cut inside a unit, pass `start`/`end` and run `clipper check`; any boundary inside a word will be flagged by QA and snapped by `clipper repair`.
5. **Target 20-55 s** total. Hard cap 90 s.
6. **No duplicate ideas.** Always pass `--idea "..."` to `clipper new` and read the duplicate warnings.
7. **Captions on** (preset `bold` default), loudness target -14 LUFS (defaults). SFX sparingly: `whoosh` at the first cut, `click`/`pop` on mid cuts, `impact` on the payoff.

## Workflow (copy these steps)

```bash
clipper doctor                                  # 1. environment must be OK
clipper ingest <file-or-url> --name <slug>      # 2. -> src-xxxxxxxxxx
clipper index <src> --asr                       # 3. speech+faces+transcript (or --transcript file.srt|json)
clipper brief <src>                             # 4. read units + hook suggestions
clipper new <src> --name <slug> --idea "..."    # 5. -> r-YYYYMMDD-slug, writes edit.json + brief.md
```

### MCP alternative

If your client speaks MCP, run `clipper mcp` (stdio). The same commands are exposed as tools: `clipper_doctor`, `clipper_ingest`, `clipper_index`, `clipper_brief`, `clipper_new`, `clipper_check`, `clipper_render`, `clipper_qa`, `clipper_repair`, `clipper_variants`, `clipper_score`, `clipper_ledger_list`, `clipper_ledger_check_idea`, `clipper_batch_render`. Results are JSON text; `isError` is true when the CLI exits non-zero.

### Content Rewards MCP (project-scoped)

This repo's `opencode.json` enables the remote `content-rewards` MCP (OAuth, signed in by the user via `/mcps`). Once connected, its tools let you read the user's Content Rewards campaigns, submissions and earnings, and (only if the user chose "Read and write") submit the user's own post to a campaign. Use the read tools to check campaign rules/budgets. Submit only when the user explicitly asks, only after `clipper qa` passed, and only for the exact output file + platform the user approved.

### Campaign briefs (required)

Before editing for a campaign, read `campaigns/<campaign>.md` — rules, required caption words, tags, mandatory beats and payout floors. The brief is the source of truth. The Content Rewards creator MCP does not expose brief text or resources yet (`get_campaign` / `list_campaign_resources` fail for a creator sign-in; `list_my_campaigns` returns terms only), so a joined campaign's brief is saved once into `campaigns/` from the brief link (Google Doc export / Dropbox `dl=1` both work without login). Check every clip against that file before posting.

### Batch

```bash
clipper batch index ep01.mp4 ep02.mp4 --asr --model base     # ingest+index several sources
clipper batch render <run1> <run2> --workers 2               # render runs in parallel
```

6. Open `.clipper/runs/<run>/edit.json` (and `.clipper/sources/<src>/transcript.md` if `brief.md` is not enough). Fill `segments`:

```json
{"segments": [
  {"unit": "u004", "role": "hook",    "sfx": [{"at": 0.0, "name": "whoosh", "gain_db": -10}]},
  {"unit": "u009", "role": "premise"},
  {"unit": "u015", "role": "point"},
  {"unit": "u021", "role": "payoff",  "sfx": [{"at": 0.0, "name": "impact", "gain_db": -10}]}
]}
```

7. Validate, render, check, and (only if QA fails) repair:

```bash
clipper check <run>              # must print VALID; fix errors, read warnings
clipper render <run> --preview   # fast half-size check (optional)
clipper render <run>             # final 1080x1920 output.mp4 (reports cached beats)
clipper qa <run>                 # exit 0 only when status=pass
clipper repair <run>             # only if qa failed: auto-fix, re-render, re-check
```

8. Optional: `clipper variants <run> --hooks u009,u015` to test other cold-opens.
9. Report to the user: run id, output path, total duration, QA status, ledger entry. Then stop. Do not post anywhere without human approval.

## Useful flags

- Every command accepts `--json` (before or after the subcommand) for machine-readable output.
- `--home <dir>` selects the state directory; default `./.clipper`.
- `clipper brief <src> --grep word`, `--from 00:30 --to 01:10`, `--limit 40`, `--json`.
- `clipper render <run> --preview` (540x960 ultrafast), `--threads N`, `--out path`.
- `clipper new <src> --name <slug> --idea "one-line idea" --title "Display title"`.

## edit.json quick reference

- Top level: `version` (1), `source` (required), `title`, `idea`, `format` (`vertical` 1080x1920 | `square` 1080x1080 | `landscape` 1920x1080), `fps` (default 30), `captions` (`{"enabled": true, "preset": "bold|clean|top"}` or `false`), `crop` (`{"mode": "auto|center|left|right|face|custom", "x": 0.5, "y": 0.5, "zoom": 1.0}`), `audio` (`{"target_lufs": -14, "true_peak": -1.0, "fade_ms": 30}`), `music` (`null` or `{"file": "path", "gain_db": -22, "duck": true}`), `sfx` (top-level events `[{"at": seconds, "name": "...", "gain_db": -8}]`), `segments`.
- Segment: `unit` (preferred) or `start`/`end` in source seconds; `role`; `speed` (0.5-2.0); `caption` (default true); `crop` override; `sfx` events relative to the segment start (seconds).
- SFX names: `whoosh`, `pop`, `impact`, `riser`, `ding`, `click`.
- Segments play in order; output timeline = sum of `(end-start)/speed`.

## When something fails

- `clipper check` errors (exit 2 / `INVALID`): fix `edit.json` — usually an unknown unit id or `end <= start`.
- `clipper qa` fail (exit 1): read the failed check. If `mid_word_cut`, `dead_air`, `face_in_frame` or `loudness` -> run `clipper repair <run>`. If it is still failing, rewrite the offending segment with explicit snapped `start`/`end` from `transcript.md`, then `clipper render` again.
- `ffmpeg not found` -> `clipper doctor`; install FFmpeg on PATH or set `CLIPPER_FFMPEG` / `CLIPPER_FFPROBE`.
- Never edit files under `.clipper/sources/<src>/index.json` or `units.json` by hand; re-run `clipper index`.

## Do not

- Do not hand-edit `captions.ass`, `filter.txt` or `edit.resolved.json` (regenerated on render).
- Do not skip `check` or `qa`.
- Do not reuse an idea already in the ledger without a clear reason.
- Do not post, spend, or delete anything without the founder's explicit approval.
