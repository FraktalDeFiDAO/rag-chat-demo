"""Shared validation, bounded HTTP I/O and local server protections."""
from __future__ import annotations

import hashlib
import json
import math
import os
import secrets
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

MAX_BODY = 65536


class Problem(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def text(value: object, name: str, limit: int = 4000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise Problem(400, f"{name} must be a nonempty string of at most {limit} characters")
    return value.strip()


def fields(value: object, required: set[str], optional: set[str] | None = None) -> dict:
    if not isinstance(value, dict) or not required <= value.keys() or value.keys() - required - (optional or set()):
        raise Problem(400, f"Expected fields: {', '.join(sorted(required))}")
    return value


def credential(value: str | None, name: str) -> str:
    if not value or len(value) < 24 or not value.isascii() or value.startswith("replace"):
        raise Problem(500, f"Set {name} to a distinct random token with at least 24 characters")
    return value


def json_http(url: str, payload: object | None = None, *, token: str = "", timeout: float = 15,
              headers: dict | None = None, retries: int = 0) -> dict:
    if not 0 <= retries <= 2:
        raise Problem(500, "HTTP retries must be between zero and two")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
        raise Problem(502, "Configured endpoint must be an HTTP(S) URL without credentials")
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1", "gateway", "desk", "rag"}:
        raise Problem(502, "Remote endpoints require HTTPS")
    data = None if payload is None else json.dumps(payload, allow_nan=False).encode()
    h = {"Accept": "application/json", **(headers or {})}
    if data is not None:
        h["Content-Type"] = "application/json"
    if token:
        h["Authorization"] = "Bearer " + token
    for attempt in range(retries + 1):
        try:
            with urlopen(Request(url, data=data, headers=h), timeout=timeout) as response:
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise Problem(502, "Upstream response exceeds limit")
                result = json.loads(raw)
                if not isinstance(result, dict):
                    raise ValueError("not an object")
                return result
        except HTTPError as exc:
            if attempt < retries and exc.code in {429, 502, 503, 504}:
                time.sleep(.1 * 2 ** attempt)
                continue
            raise Problem(502, f"Upstream returned HTTP {exc.code}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            if attempt < retries:
                time.sleep(.1 * 2 ** attempt)
                continue
            raise Problem(502, "Upstream unavailable") from exc
        except ValueError as exc:
            raise Problem(502, "Upstream returned invalid JSON") from exc


class Handler(BaseHTTPRequestHandler):
    server_version = "Copper/0.1"

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *_args):
        pass  # Access logs must not accidentally contain bearer tokens or ticket contents.

    def protect(self):
        host = self.headers.get("Host", "")
        hostname = urlparse("http://" + host).hostname
        if hostname not in self.server.allowed_hosts:
            raise Problem(403, "Host is not allowed")
        origin = self.headers.get("Origin")
        if origin is not None and origin not in self.server.allowed_origins:
            raise Problem(403, "Origin is not allowed")
        if self.headers.get("Transfer-Encoding"):
            raise Problem(400, "Transfer encoding is not supported")

    def body(self):
        if self.headers.get_content_type() != "application/json":
            raise Problem(415, "Content-Type must be application/json")
        try:
            size = int(self.headers.get("Content-Length", "-1"))
        except ValueError as exc:
            raise Problem(400, "Invalid Content-Length") from exc
        if not 0 < size <= MAX_BODY:
            raise Problem(413, "Request body must be between 1 and 65536 bytes")
        try:
            data = self.rfile.read(size)
            if len(data) != size:
                raise ValueError("short body")
            return json.loads(data, parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite JSON")))
        except (ValueError, UnicodeError) as exc:
            raise Problem(400, "Invalid JSON") from exc

    def reply(self, status: int, payload: object = None):
        data = b"" if payload is None else json.dumps(payload, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if data:
            self.wfile.write(data)

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def dispatch(self, method: str):
        try:
            self.protect()
            self.route(method)
        except Problem as exc:
            self.reply(exc.status, {"error": str(exc)})
        except Exception:
            self.reply(500, {"error": "Internal error; inspect local service configuration"})


def server(handler, app, host="127.0.0.1", port=8791):
    if host not in {"127.0.0.1", "::1", "0.0.0.0"}:
        raise Problem(500, "Unsupported bind address")
    if host == "0.0.0.0" and os.environ.get("COPPER_CONTAINER") != "1":
        raise Problem(500, "Wildcard binds require COPPER_CONTAINER=1 and loopback-only published ports")
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    httpd.app = app
    httpd.allowed_hosts = {"localhost", "127.0.0.1", "::1", "gateway", "desk"}
    httpd.allowed_origins = {f"http://{h}:{p}" for h in ("localhost", "127.0.0.1") for p in (8791, 8792, httpd.server_port)}
    httpd.timeout = 15
    return httpd

