"""The Docker lab: a thin wrapper around `docker compose` for rc-test/compose.yml."""

from __future__ import annotations

import os
import socket
import subprocess
from pathlib import Path

PROJECT = "glrc"
LAB_NETWORK = f"{PROJECT}_lab"
SUBNET = "10.231.77.0/24"

# Addresses on the lab network (see compose.yml)
IP = {
    "fresh": "10.231.77.10",
    "upgrade": "10.231.77.11",
    "restore": "10.231.77.12",
    "real": "10.231.77.13",
    "scratch": "10.231.77.14",
    "agent-host": "10.231.77.20",
    "agent-clone": "10.231.77.21",
    "dev-web": "10.231.77.30",
    "dev-nas": "10.231.77.31",
    "dev-conflict": "10.231.77.40",
    "dev-twin": "10.231.77.42",
    "dev-swap-a": "10.231.77.44",
    "dev-swap-b": "10.231.77.45",
    "webhook": "10.231.77.50",
}
MAC = {
    "agent-host": "02:42:ac:1f:4d:14",
    "dev-web": "02:42:ac:1f:4d:1e",
    "dev-nas": "02:42:ac:1f:4d:1f",
    "dev-conflict-a": "02:42:ac:1f:4d:28",
    "dev-conflict-b": "02:42:ac:1f:4d:29",
    "dev-twin-a": "02:42:ac:1f:4d:2a",
    "dev-twin-b": "02:42:ac:1f:4d:2b",
    "dev-swap-a": "02:42:ac:1f:4d:2c",
    "dev-swap-b": "02:42:ac:1f:4d:2d",
    "webhook": "02:42:ac:1f:4d:32",
}
# Devices every scan of the lab must find (service -> address)
SCAN_TARGETS = ("agent-host", "dev-web", "dev-nas", "dev-conflict", "webhook")


def url(service: str) -> str:
    return f"http://{IP[service]}:8000"


class LabError(RuntimeError):
    pass


class Lab:
    def __init__(self, compose_file: Path, env: dict[str, str], log_dir: Path):
        self.compose_file = compose_file
        self.env = {**os.environ, **env}
        self.log_dir = log_dir

    # -- docker -------------------------------------------------------------------------------
    def _run(self, args: list[str], *, env: dict[str, str] | None = None, check: bool = True,
             capture: bool = True, input_bytes: bytes | None = None, timeout: float = 900) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            # Never hand the terminal to docker: an interactive run reads the answers from it
            args, env={**self.env, **(env or {})}, input=input_bytes,
            stdin=subprocess.DEVNULL if input_bytes is None else None,
            stdout=subprocess.PIPE if capture else None, stderr=subprocess.STDOUT if capture else None,
            timeout=timeout,
        )
        if check and proc.returncode != 0:
            out = (proc.stdout or b"").decode("utf-8", "replace")[-2000:]
            raise LabError(f"{' '.join(args[:6])} ... failed ({proc.returncode}):\n{out}")
        return proc

    def compose(self, *args: str, env: dict[str, str] | None = None, check: bool = True,
                capture: bool = True, timeout: float = 900) -> subprocess.CompletedProcess:
        return self._run(["docker", "compose", "-p", PROJECT, "-f", str(self.compose_file), *args],
                         env=env, check=check, capture=capture, timeout=timeout)

    def container(self, service: str) -> str:
        return f"{PROJECT}-{service}-1"

    # -- lifecycle ----------------------------------------------------------------------------
    def build(self, force: bool = False) -> None:
        """Build the lab images (agent host, simulated device) unless they are there already."""
        images = ("gravitylan-rc/agent-host:1", "gravitylan-rc/lab-device:1")
        if not force and all(self._run(["docker", "image", "inspect", i], check=False).returncode == 0 for i in images):
            return
        self.compose("build", "agent-host", "dev-web", capture=False)

    def pull(self, *images: str) -> None:
        for image in images:
            if self._run(["docker", "image", "inspect", image], check=False).returncode != 0:
                print(f"  pulling {image} ...", flush=True)
                self._run(["docker", "pull", "-q", image], capture=False)

    def up(self, *services: str, env: dict[str, str] | None = None, recreate: bool = False) -> None:
        args = ["up", "-d", "--no-build", "--no-deps"]
        if recreate:
            args.append("--force-recreate")
        self.compose(*args, *services, env=env)

    def create(self, service: str, env: dict[str, str] | None = None) -> None:
        self.compose("create", "--no-build", service, env=env)

    def start(self, service: str) -> None:
        self.compose("start", service)

    def stop(self, *services: str) -> None:
        self.compose("stop", "-t", "15", *services)

    def rm(self, *services: str) -> None:
        self.compose("rm", "-f", "-s", *services)

    def down(self) -> None:
        self.detach_self()
        self.compose("down", "-v", "--remove-orphans", check=False)

    def exec(self, service: str, *cmd: str, user: str | None = None, check: bool = True,
             input_bytes: bytes | None = None) -> str:
        args = ["docker", "exec", "-i"]
        if user:
            args += ["-u", user]
        proc = self._run([*args, self.container(service), *cmd], check=check, input_bytes=input_bytes)
        return (proc.stdout or b"").decode("utf-8", "replace")

    def copy_into(self, src: Path, service: str, dest: str) -> None:
        self._run(["docker", "cp", f"{src}/.", f"{self.container(service)}:{dest}"])

    def logs(self, service: str, *options: str) -> list[str]:
        """The server log for a check. Raises when docker cannot give it: a missing log must not count as a clean one."""
        proc = self._run(["docker", "logs", *options, self.container(service)])
        return (proc.stdout or b"").decode("utf-8", "replace").splitlines()

    def save_logs(self) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        ps = self.compose("ps", "-a", "--format", "{{.Service}}", check=False)
        for service in sorted(set((ps.stdout or b"").decode().split())):
            out = self._run(["docker", "logs", self.container(service)], check=False)
            (self.log_dir / f"{service}.log").write_bytes(out.stdout or b"")

    # -- the runner itself on the lab network ------------------------------------------------
    @staticmethod
    def in_container() -> bool:
        return Path("/.dockerenv").exists()

    def attach_self(self) -> None:
        """Join the lab network when the runner runs in a container (the lab has no published way in)."""
        if not self.in_container():
            return
        me = socket.gethostname()
        res = self._run(["docker", "network", "connect", LAB_NETWORK, me], check=False)
        if res.returncode != 0 and b"already exists" not in (res.stdout or b""):
            raise LabError(f"could not join {LAB_NETWORK}: {(res.stdout or b'').decode()}")

    def detach_self(self) -> None:
        if self.in_container():
            self._run(["docker", "network", "disconnect", "-f", LAB_NETWORK, socket.gethostname()], check=False)

    def ensure_network(self) -> None:
        """Create the networks without starting a service, so the runner can join first."""
        self.compose("up", "--no-start", "--no-build", "dev-web", "fresh")
        self.rm("dev-web", "fresh")
