#!/usr/bin/env python3
"""Local-only one-shot reverse proxy to simulate a lost response after ticket commit.

The proxy forwards to the eval Domain API. When armed, it reads the successful
POST /v1/tickets response from upstream (the write is already committed), then
closes the downstream connection without returning that response.
"""
from __future__ import annotations

import json
import os
import socket
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = os.getenv("UPSTREAM_URL", "http://domain-api:8000").rstrip("/")
HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8000"))
ARMED = False
LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        print("[eval-fault-proxy] " + (fmt % args), flush=True)

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_GET(self) -> None:
        self._forward()

    def do_PUT(self) -> None:
        self._forward()

    def do_PATCH(self) -> None:
        self._forward()

    def do_DELETE(self) -> None:
        self._forward()

    def do_POST(self) -> None:
        global ARMED
        if self.path.split("?", 1)[0] == "/__eval/arm-lost-write-response-once":
            with LOCK:
                ARMED = True
            self._json(200, {"armed": True, "fault": "lost_write_response_once"})
            return
        self._forward()

    def _forward(self) -> None:
        global ARMED
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else None
        forwarded_headers = {}
        for name in ("Authorization", "Content-Type", "Accept", "Idempotency-Key", "X-Request-ID"):
            value = self.headers.get(name)
            if value:
                forwarded_headers[name] = value
        request = urllib.request.Request(
            UPSTREAM + self.path,
            data=body,
            headers=forwarded_headers,
            method=self.command,
        )
        status = 502
        response_body = b""
        response_headers = None
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                status = response.status
                response_body = response.read()
                response_headers = response.headers
        except urllib.error.HTTPError as exc:
            status = exc.code
            response_body = exc.read()
            response_headers = exc.headers
        except Exception as exc:
            self._json(502, {"detail": f"upstream error: {type(exc).__name__}: {exc}"})
            return

        # Drop only the first successful creation response, after upstream has
        # committed it and returned 201. The next idempotent retry is forwarded.
        should_drop = False
        if self.command == "POST" and self.path.split("?", 1)[0] == "/v1/tickets" and status == 201:
            with LOCK:
                if ARMED:
                    ARMED = False
                    should_drop = True
        if should_drop:
            print("[eval-fault-proxy] Dropping committed POST /v1/tickets response once", flush=True)
            self.close_connection = True
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.connection.close()
            except OSError:
                pass
            return

        self.send_response(status)
        content_type = response_headers.get("Content-Type") if response_headers else None
        if content_type:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(response_body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if response_body:
            self.wfile.write(response_body)
        self.close_connection = True


if __name__ == "__main__":
    print(f"[eval-fault-proxy] listening on {HOST}:{PORT}, upstream={UPSTREAM}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
