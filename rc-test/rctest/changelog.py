"""The CHANGELOG entries of one release, so every entry is either tested or listed for a manual try."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Entry:
    section: str  # Added, Changed, Fixed, Security, ...
    text: str

    @property
    def short(self) -> str:
        first = re.split(r"(?<=[.:;])\s", self.text, maxsplit=1)[0]
        return first if len(first) <= 140 else first[:137] + "..."


def release_section(changelog: Path, version: str, only: str | None = None) -> tuple[str, list[Entry]]:
    """Entries of ``## [version]``; falls back to ``[Unreleased]`` before the release is prepared."""
    text = changelog.read_text(encoding="utf-8")
    base = version.split("-", 1)[0].split("+", 1)[0]  # 0.8.1-rc.2 -> 0.8.1
    for heading in ((only,) if only else (base, "Unreleased")):
        match = re.search(rf"^## \[{re.escape(heading)}\][^\n]*\n(.*?)(?=^## \[|\Z)", text, re.M | re.S)
        if match and match.group(1).strip():
            return heading, _entries(match.group(1))
    return "", []


def _entries(body: str) -> list[Entry]:
    entries: list[Entry] = []
    section = ""
    for line in body.splitlines():
        if line.startswith("### "):
            section = line[4:].strip()
        elif line.startswith("- "):
            entries.append(Entry(section, line[2:].strip()))
        elif line.startswith("  ") and entries and line.strip():
            entries[-1].text += " " + line.strip()
    return entries
