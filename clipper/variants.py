"""Variants: clone a run with a different opening hook unit (cold-open test variants)."""

from __future__ import annotations

import copy
from pathlib import Path

from . import ledger
from .transcript import load_units, units_by_id
from .util import read_json, slugify, write_json


def make_variants(home, run_id: str, hooks: list[str], max_variants: int = 6, log=print) -> list[dict]:
    home = Path(home)
    run_dir = home / "runs" / run_id
    raw = read_json(run_dir / "edit.json")
    source_id = raw.get("source") or ""
    units_doc = load_units(home, source_id)
    by_id = units_by_id(units_doc)

    hooks = [h.strip() for h in hooks if h.strip()]
    created: list[dict] = []
    base_hook = (raw.get("segments") or [{}])[0].get("unit")
    seen: set[str] = set()
    for hook in hooks:
        if len(created) >= max_variants:
            break
        if hook in seen or hook == base_hook:
            continue
        seen.add(hook)
        if hook not in by_id:
            log(f"[variants] skip {hook}: unknown unit")
            continue
        variant_id = slugify(f"{run_id}-hook-{hook}", maxlen=64)
        vdir = home / "runs" / variant_id
        ix = 2
        while vdir.exists():
            variant_id = slugify(f"{run_id}-hook-{hook}", maxlen=56) + f"-{ix}"
            vdir = home / "runs" / variant_id
            ix += 1

        segs = copy.deepcopy(raw.get("segments") or [])
        # new opening segment: the hook unit as cold open
        new_first = {"unit": hook, "role": "hook"}
        rest = [s for s in segs if s.get("unit") != hook]
        variant_segments = [new_first] + rest
        variant = copy.deepcopy(raw)
        variant["segments"] = variant_segments
        variant["idea"] = (raw.get("idea") or "") + f" | hook variant {hook}"
        variant["title"] = (raw.get("title") or raw.get("name") or run_id) + f" [hook {hook}]"
        variant["notes"] = f"variant of {run_id}; new opening hook = {hook}"

        vdir.mkdir(parents=True, exist_ok=True)
        write_json(vdir / "edit.json", variant)
        ledger.add_run(home, variant_id, source_id, variant_id, variant["title"], variant["idea"])
        ledger.add_idea(home, variant["idea"], variant_id, source_id)
        ledger.update_run(home, variant_id, meta={"units": [hook] + [s.get("unit") for s in rest if s.get("unit")], "hook": hook})
        created.append({"run": variant_id, "hook": hook, "text": by_id[hook]["text"][:120], "path": str(vdir)})
        log(f"[variants] {variant_id}  hook {hook}: {by_id[hook]['text'][:80]}")
    return created
