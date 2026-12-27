# edit.json reference

The edit plan is a single JSON object written by the agent and read by `clipper check`, `render`, `score`, `variants`.

## Top level

| Key | Type | Default | Notes |
| --- | --- | --- | --- |
| `version` | int | 1 | must be 1 |
| `source` | string | required | must match the run's source id (`src-...`) |
| `title` | string | `""` | used in mp4 metadata and ledger |
| `idea` | string | `""` | one-line idea; used by ledger duplicate detection |
| `format` | string | `vertical` | `vertical` 1080x1920, `square` 1080x1080, `landscape` 1920x1080 |
| `width`, `height` | int | from format | explicit override (forced even) |
| `fps` | int | 30 | 15-60 |
| `captions` | object or `false` | `{"enabled": true, "preset": "bold"}` | presets: `bold`, `clean`, `top` |
| `crop` | object | `{"mode": "auto", "x": 0.5, "y": 0.5, "zoom": 1.0}` | default for segments |
| `audio` | object | `{"target_lufs": -14.0, "true_peak": -1.0, "fade_ms": 30}` | loudness range -30..-8 LUFS; true peak -6..-0.1 dBTP; fade 0..200 ms |
| `music` | object or `null` | `null` | `{"file": "path.mp3", "gain_db": -22, "duck": true}`; relative path resolves against the run directory |
| `sfx` | array | `[]` | timeline events: `{"at": seconds, "name": "whoosh", "gain_db": -8}` |
| `segments` | array | required, non-empty | ordered cut list |

## Segment

| Key | Type | Default | Notes |
| --- | --- | --- | --- |
| `unit` | string | - | transcript unit id like `u012` (preferred) |
| `start`, `end` | number (source seconds) | unit's start/end | explicit override or range-only segment |
| `role` | string | `""` | suggested: `hook`, `tease`, `premise`, `point`, `payoff`, `callback`, `cta` |
| `speed` | number | 1.0 | 0.5-2.0 (video + audio, captions re-timed) |
| `caption` | bool | true | set false to skip captions on this segment |
| `crop` | object | inherits top-level | `mode`: `auto`, `face`, `center`, `left`, `right`, `custom`; `x`/`y` 0..1 (custom focus); `zoom` 1.0-2.0 |
| `sfx` | array | `[]` | events relative to the segment's output start: `{"at": 0.0, "name": "pop", "gain_db": -10}` |
| `note` | string | `""` | free text, ignored by render |

## SFX names

`whoosh` (0.38 s noise sweep), `pop` (0.085 s blip), `impact` (0.42 s thump), `riser` (0.55 s sweep), `ding` (0.6 s), `click` (0.035 s). Generated at `state/sfx/*.wav`.

## Units vs explicit ranges

- `{"unit": "u012"}` resolves to the unit's snapped start/end (speech-boundary aligned).
- `{"unit": "u012", "start": 10.0}` overrides only the start.
- `{"start": 10.0, "end": 14.5}`: works without a unit; words are collected from any overlapping units for captions.

Timeline: segments play in order; output length = sum of `(end - start) / speed`. Caption word times are mapped to the output timeline (`t_out = t_seg_start + (source_t - seg_start) / speed`).

## Validation

`resolve()` collects every error and raises `EditError` listing all of them:

- missing/unknown `source`, unknown `unit`
- missing numeric `start`/`end`, `end <= start`, negative start
- `speed` outside 0.5-2.0, `fps` outside 15-60
- `format` unknown (unless width/height given)
- `crop.mode` not in the list, `zoom` outside 1.0-2.0
- `audio.target_lufs` outside -30..-8, `true_peak` outside -6..-0.1
- unknown SFX name, negative `sfx.at`, `music` without `file`
- empty or missing `segments`

Warnings (don't block): unknown keys, end past source end (clamped), segment > 90 s, free-text role, no transcript words for captions, total < 12 s or > 90 s, mid-word boundaries (reported by `check`, failed by `qa`), first role not `hook`, duplicate idea or reused hook unit (ledger).

## Example

```json
{
  "version": 1,
  "source": "src-1a2b3c4d5e",
  "title": "Skill beats money",
  "idea": "you need a paid skill, not money",
  "format": "vertical",
  "fps": 30,
  "captions": {"enabled": true, "preset": "bold"},
  "crop": {"mode": "auto", "zoom": 1.05},
  "audio": {"target_lufs": -14.0, "true_peak": -1.0, "fade_ms": 30},
  "music": {"file": "beds/tense.mp3", "gain_db": -24, "duck": true},
  "sfx": [{"at": 11.2, "name": "riser", "gain_db": -18}],
  "segments": [
    {"unit": "u004", "role": "hook", "sfx": [{"at": 0.0, "name": "whoosh", "gain_db": -10}]},
    {"unit": "u009", "role": "premise"},
    {"unit": "u015", "role": "point", "speed": 1.1},
    {"unit": "u021", "role": "payoff", "sfx": [{"at": 0.0, "name": "impact", "gain_db": -10}]}
  ]
}
```

## Status lifecycle

`draft` (new) -> `rendered` (render done) -> `qa_pass` / `qa_fail` -> `posted` (mark posted).
