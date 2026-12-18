"""Results of one run and the Markdown report that goes into the pre-release."""

from __future__ import annotations

import time
import traceback
from contextlib import contextmanager
from dataclasses import dataclass, field

PASS, FAIL, MANUAL, SKIP = "pass", "fail", "manual", "skip"
_ICON = {PASS: "✅", FAIL: "❌", MANUAL: "✋", SKIP: "➖"}
_COLOUR = {PASS: "\033[32m", FAIL: "\033[31m", MANUAL: "\033[33m", SKIP: "\033[90m"}


@dataclass
class Step:
    status: str
    text: str


@dataclass
class Item:
    """One line of the checklist, or one CHANGELOG entry, or one manual check."""

    key: str
    title: str
    steps: list[Step] = field(default_factory=list)
    status: str | None = None  # set explicitly, otherwise derived from the steps
    note: str = ""
    seconds: float = 0.0

    @property
    def result(self) -> str:
        if self.status:
            return self.status
        if any(s.status == FAIL for s in self.steps):
            return FAIL
        if any(s.status == MANUAL for s in self.steps):
            return MANUAL
        if self.steps and all(s.status == SKIP for s in self.steps):
            return SKIP
        return PASS if self.steps else MANUAL


class Recorder:
    """Collects steps for the item being run and prints them as they happen."""

    def __init__(self) -> None:
        self.items: list[Item] = []
        self.current: Item | None = None
        self.colour = True

    def _print(self, status: str, text: str, indent: str = "    ") -> None:
        colour, reset = (_COLOUR[status], "\033[0m") if self.colour else ("", "")
        print(f"{indent}{colour}{status.upper():6}{reset} {text}", flush=True)

    @contextmanager
    def item(self, key: str, title: str):
        item = Item(key, title)
        self.items.append(item)
        self.current = item
        print(f"\n▶ {title}", flush=True)
        started = time.monotonic()
        try:
            yield item
        except Exception as exc:  # a failing check never stops the run
            detail = f"{type(exc).__name__}: {exc}"
            item.steps.append(Step(FAIL, f"stopped: {detail}"))
            self._print(FAIL, f"stopped: {detail}")
            if not isinstance(exc, (AssertionError, TimeoutError)):
                print(traceback.format_exc(limit=4), flush=True)
        finally:
            item.seconds = time.monotonic() - started
            self.current = None

    def step(self, status: str, text: str) -> None:
        assert self.current is not None, "step outside an item"
        self.current.steps.append(Step(status, text))
        self._print(status, text)

    def ok(self, text: str) -> None:
        self.step(PASS, text)

    def fail(self, text: str) -> None:
        self.step(FAIL, text)

    def manual(self, text: str) -> None:
        self.step(MANUAL, text)

    def skip(self, text: str) -> None:
        self.step(SKIP, text)

    def check(self, condition: bool, text: str, detail: str = "") -> bool:
        """A step that passes or fails; the detail is added only on failure."""
        self.step(PASS if condition else FAIL, text if condition or not detail else f"{text} ({detail})")
        return condition


_SUFFIX = {PASS: "", FAIL: " ❌ failed in rc-test", MANUAL: " (by hand)", SKIP: " (n/a)"}


def render(meta: dict[str, str], checklist: list[Item], changes: list[Item], manual: list[Item],
           wording: dict[str, str] | None = None) -> str:
    """The report; ``wording`` maps a checklist title to its full text in docs/RELEASING.md."""
    wording = wording or {}
    lines = [f"# Release checklist {meta['version']}", ""]
    lines += [f"- **{k}:** {v}" for k, v in meta.items() if k != "version"]
    lines += ["", "Legend: ✅ passed automatically · ❌ failed · ✋ to check by hand · ➖ not applicable", ""]

    lines += ["## Checklist", "", "Paste this block into the pre-release:", "", "```markdown"]
    for item in checklist:
        tick = "x" if item.result == PASS else " "
        text = wording.get(item.title, f"**{item.title}**")
        lines.append(f"- [{tick}] {text}{_SUFFIX[item.result]}")
    lines += ["```", ""]

    for title, items in (("Details", checklist), ("What changed (CHANGELOG)", changes), ("Checked by hand", manual)):
        if items:
            lines += [f"## {title}", ""]
            for item in items:
                lines += _item_lines(item)
    return "\n".join(lines)


def _item_lines(item: Item) -> list[str]:
    """One item of a details section: heading, duration, its steps and the note."""
    lines = [f"### {_ICON[item.result]} {item.title}"]
    if item.seconds:
        lines.append(f"_{item.seconds:.0f}s_")
    lines.append("")
    lines += [f"- {_ICON[step.status]} {step.text}" for step in item.steps]
    if item.note:
        lines.append(f"- 📝 {item.note}")
    lines.append("")
    return lines


def summary(items: list[Item]) -> dict[str, int]:
    counts = {PASS: 0, FAIL: 0, MANUAL: 0, SKIP: 0}
    for item in items:
        counts[item.result] += 1
    return counts
