"""A simulated device in the RC test lab, or the webhook receiver.

DEVICE_PORTS: TCP ports that answer (HTTP on each, so the scanner sees a web service).
WEBHOOK=1: also record every POST and return them on GET /events (the webhook receiver).
Standard library only, so the image needs no package downloads.
"""

import json
import os
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NAME = os.environ.get("DEVICE_NAME", "lab-device")
EVENTS: list[dict] = []
LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    server_version = "lab-device/1"

    def log_message(self, fmt, *args):  # keep the container log readable
        print(f"{self.address_string()} {fmt % args}", flush=True)

    def _send(self, status: int, body: bytes, ctype: str = "text/html") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/events"):
            with LOCK:
                body = json.dumps(EVENTS).encode()
            return self._send(200, body, "application/json")
        self._send(200, f"<html><head><title>{NAME}</title></head><body>{NAME}</body></html>".encode())

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw or b"null")
        except ValueError:
            payload = raw.decode("utf-8", "replace")
        with LOCK:
            EVENTS.append({"path": self.path, "headers": dict(self.headers.items()), "body": payload})
        self._send(200, b'{"ok": true}', "application/json")

    def do_DELETE(self):
        if self.path.startswith("/events"):
            with LOCK:
                EVENTS.clear()
        self._send(204, b"")


def serve(port: int) -> None:
    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    ports = [int(p) for p in os.environ.get("DEVICE_PORTS", "80").split(",") if p.strip()]
    if os.environ.get("WEBHOOK") == "1" and 80 not in ports:
        ports.append(80)
    for port in ports[1:]:
        threading.Thread(target=serve, args=(port,), daemon=True).start()
    print(f"{NAME}: listening on {ports}", flush=True)
    serve(ports[0])
