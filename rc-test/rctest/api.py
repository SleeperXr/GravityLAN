"""A small GravityLAN API client on the standard library (cookie session, step-up, uploads)."""

from __future__ import annotations

import http.cookiejar
import json
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any


class ApiError(RuntimeError):
    def __init__(self, method: str, path: str, status: int, body: str):
        super().__init__(f"{method} {path} -> HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body or b"null")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    """One browser-like session against one instance."""

    def __init__(self, base_url: str, timeout: float = 20.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPCookieProcessor(self.jar))
        self.password: str | None = None

    # -- raw requests -------------------------------------------------------------------------
    def request(self, method: str, path: str, *, json_body: Any = None, data: bytes | None = None,
                headers: dict[str, str] | None = None, cookies: bool = True) -> Response:
        hdrs = dict(headers or {})
        if json_body is not None:
            data = json.dumps(json_body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(self.base_url + path, data=data, headers=hdrs, method=method)
        opener = self._opener if cookies else urllib.request.build_opener(_NoRedirect())
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                return Response(resp.status, dict(resp.headers.items()), resp.read())
        except urllib.error.HTTPError as exc:
            return Response(exc.code, dict(exc.headers.items()), exc.read())

    def call(self, method: str, path: str, expect: tuple[int, ...] = (200,), **kwargs) -> Any:
        resp = self.request(method, path, **kwargs)
        if resp.status not in expect:
            raise ApiError(method, path, resp.status, resp.body.decode("utf-8", "replace"))
        if not resp.body:
            return None
        try:
            return resp.json()
        except ValueError:
            return resp.body.decode("utf-8", "replace")

    def get(self, path: str, **kw) -> Any:
        return self.call("GET", path, **kw)

    def post(self, path: str, body: Any = None, **kw) -> Any:
        return self.call("POST", path, json_body=body if body is not None else {}, **kw)

    def patch(self, path: str, body: Any, **kw) -> Any:
        return self.call("PATCH", path, json_body=body, **kw)

    def put(self, path: str, body: Any, **kw) -> Any:
        return self.call("PUT", path, json_body=body, **kw)

    def upload(self, path: str, field: str, filename: str, content: bytes, expect=(200,)) -> Any:
        boundary = uuid.uuid4().hex
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{filename}\"\r\n"
            f"Content-Type: application/json\r\n\r\n"
        ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
        return self.call("POST", path, data=body, expect=expect,
                         headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})

    # -- GravityLAN flows ---------------------------------------------------------------------
    def wait_healthy(self, timeout: float = 120.0) -> dict:
        deadline = time.monotonic() + timeout
        last = "no answer"
        while time.monotonic() < deadline:
            try:
                resp = self.request("GET", "/api/health", cookies=False)
                if resp.status == 200 and resp.json().get("status") == "ok":
                    return resp.json()
                last = f"HTTP {resp.status}"
            except (OSError, ValueError) as exc:
                last = str(exc)
            time.sleep(1.0)
        raise TimeoutError(f"{self.base_url} did not become healthy within {timeout:.0f}s ({last})")

    def setup_status(self) -> dict:
        return self.get("/api/setup/status")

    def complete_setup(self, password: str, subnets: list[str] | None = None, restored: bool = False) -> dict:
        body: dict[str, Any] = {"admin_password": password, "restored": restored}
        if subnets is not None:
            body["subnets"] = subnets
        result = self.post("/api/setup/complete", body)
        self.password = password
        return result

    def login(self, password: str | None = None) -> None:
        password = password or self.password
        self.post("/api/auth/login", {"password": password})
        self.password = password

    def step_up(self, scope: str) -> None:
        self.post("/api/auth/step-up", {"password": self.password, "scope": scope})

    def start_scan(self, subnets: list[str], timeout: float = 240.0) -> dict:
        self.post("/api/scanner/start", {"subnets": subnets})
        return self.wait_scan(timeout)

    def wait_scan(self, timeout: float = 240.0) -> dict:
        deadline = time.monotonic() + timeout
        status: dict = {}
        time.sleep(1.0)
        while time.monotonic() < deadline:
            status = self.get("/api/scanner/status")
            if status.get("status") in ("completed", "failed", "cancelled", "idle"):
                return status
            time.sleep(2.0)
        raise TimeoutError(f"scan did not finish within {timeout:.0f}s (last: {status})")

    def scan_before_setup(self, subnets: list[str], expect_ips: list[str], timeout: float = 240.0) -> list[dict]:
        """Wizard-style first scan: before the setup the scan status is closed, so wait for the hosts."""
        self.post("/api/scanner/start", {"subnets": subnets})
        deadline = time.monotonic() + timeout
        found: list[dict] = []
        while time.monotonic() < deadline:
            found = self.get("/api/scanner/discovered")
            if set(expect_ips) <= {h.get("ip") for h in found}:
                return found
            time.sleep(2.0)
        missing = sorted(set(expect_ips) - {h.get("ip") for h in found})
        raise TimeoutError(f"first scan did not find {missing} within {timeout:.0f}s")

    def devices(self) -> list[dict]:
        return self.get("/api/devices")

    def device_by_ip(self, ip: str) -> dict | None:
        return next((d for d in self.devices() if d.get("ip") == ip), None)

    def has_session_cookie(self) -> bool:
        return any(c.name == "gravitylan_token" for c in self.jar)
