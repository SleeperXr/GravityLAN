"""Everything a check needs: the lab, the recorder, the images under test and shared state."""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .api import Client
from .lab import Lab, url
from .report import Recorder


@dataclass
class Context:
    lab: Lab
    rec: Recorder
    repo: Path
    out: Path
    image: str
    old_image: str
    version: str = ""  # of the image under test, from the image itself
    old_version: str = ""
    release: str = ""  # what was tagged: VERSION, or the RC named by the image tag (0.8.1-rc.2)
    agent_version: str = ""
    old_agent_version: str = ""
    browser: bool = True
    real_data: Path | None = None
    password: str = field(default_factory=lambda: "rc-" + secrets.token_urlsafe(12))
    root_password: str = field(default_factory=lambda: secrets.token_urlsafe(12))
    state: dict[str, Any] = field(default_factory=dict)  # handed from one check to the next

    def client(self, service: str, login: bool = True) -> Client:
        c = Client(url(service))
        c.password = self.password
        if login:
            c.login()
        return c

    @property
    def image_version(self) -> str:
        """What the image itself reports (``version`` may carry "+main" for a local build of main)."""
        return self.version.split("+", 1)[0]

    @property
    def shots(self) -> Path:
        return self.out / "screenshots"
