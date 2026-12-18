"""Version-specific checks: one module per release in rctest/releases/ (v0_8_1.py for 0.8.1).

A module lists ``CHANGES``: for each CHANGELOG entry (matched by the start of its text) either a
function that tries it in the lab, or the reason it needs no lab run (``covered=``). Entries
without a match are listed as "try by hand". ``MANUAL`` adds release-specific manual checks.
"""

from __future__ import annotations

import importlib
import re
from dataclasses import dataclass
from typing import Callable

from .changelog import Entry
from .context import Context
from .report import FAIL, MANUAL, PASS, SKIP, Item, Recorder, Step


@dataclass
class Change:
    match: str  # the CHANGELOG entry starts with (or contains) this text
    run: Callable[[Context], None] | None = None
    covered: str = ""  # instead of run: "unit tests", "CI", "docs only", ...
    by_hand: str = ""  # instead of run: what to try by hand

    def matches(self, entry: Entry) -> bool:
        return entry.text.startswith(self.match) or self.match in entry.text


def load(version: str):
    base = version.split("-", 1)[0]
    name = "v" + base.replace(".", "_")
    try:
        return importlib.import_module(f"rctest.releases.{name}")
    except ModuleNotFoundError as exc:
        if exc.name != f"rctest.releases.{name}":
            raise
        return None


def load_next(released: str):
    """For a build of main after ``released``: the module of the next release, if one is there yet."""
    import pkgutil

    from . import releases

    def key(name: str) -> tuple[int, ...]:
        return tuple(int(p) for p in name[1:].split("_"))

    names = sorted((m.name for m in pkgutil.iter_modules(releases.__path__) if re.fullmatch(r"v\d+_\d+_\d+", m.name)), key=key)
    later = [n for n in names if key(n) > tuple(int(p) for p in released.split("."))]
    return importlib.import_module(f"rctest.releases.{later[0]}") if later else None


def _run_change(ctx: Context, rec: Recorder, change: Change, title: str) -> Item:
    """Run a change's lab check; the item goes to the change list, not the recorder's checklist."""
    with rec.item("change", title) as item:
        change.run(ctx)
    rec.items.remove(item)
    return item


def _unrun_change(change: Change | None, title: str) -> Item:
    """An entry without a lab run: covered elsewhere (n/a), or to try by hand."""
    item = Item("change", title)
    if change and change.covered:
        item.steps.append(Step(SKIP, f"no lab run needed: {change.covered}"))
    else:
        item.steps.append(Step(MANUAL, change.by_hand if change and change.by_hand else "try it once by hand"))
    print(f"\n▶ {title}\n    {item.result.upper():6} {item.steps[0].text}", flush=True)
    return item


def run_changes(ctx: Context, entries: list[Entry], module) -> list[Item]:
    rec: Recorder = ctx.rec
    changes: list[Change] = list(getattr(module, "CHANGES", [])) if module else []
    items: list[Item] = []
    for entry in entries:
        change = next((c for c in changes if c.matches(entry)), None)
        title = f"{entry.section}: {entry.short.rstrip(':')}"
        if change and change.run:
            items.append(_run_change(ctx, rec, change, title))
        else:
            items.append(_unrun_change(change, title))
    unused = [c.match for c in changes if not any(c.matches(e) for e in entries)]
    if unused:
        print(f"\n(release checks without a CHANGELOG entry: {unused})", flush=True)
    return items


def changes_summary(items: list[Item]) -> Item:
    """The checklist line "What changed": passed when every entry passed or needs no lab run."""
    line = Item("changes", "What changed:")
    tried = [i for i in items if i.result in (PASS, FAIL)]
    line.steps.append(Step(PASS if tried else SKIP, f"{len(tried)} of {len(items)} CHANGELOG entries tried in the lab"))
    failed = [i.title for i in items if i.result == FAIL]
    if failed:
        line.steps.append(Step(FAIL, "failed: " + "; ".join(failed)))
    by_hand = [i.title for i in items if i.result == MANUAL]
    if by_hand:
        line.steps.append(Step(MANUAL, f"{len(by_hand)} to try by hand (see below)"))
    return line
