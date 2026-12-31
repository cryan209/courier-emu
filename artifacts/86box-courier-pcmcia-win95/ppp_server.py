#!/usr/bin/env python3
"""Loopback HTTP peer for the Win95 Courier PC Card PPP test."""
from http.server import BaseHTTPRequestHandler, HTTPServer

UP, DOWN = 16384, 32768


class Peer(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path not in ("/call1", "/call2"):
            self.send_error(404)
            return
        if self.headers.get("Content-Length") != str(UP):
            self.send_error(400, "Unexpected body length")
            return
        call = int(self.path[-1])
        self.connection.settimeout(40)
        want = bytes((i * 17 ^ (i >> 4) ^ (call * 71)) & 255 for i in range(UP))
        if self.rfile.read(UP) != want:
            self.send_error(400, "Upload did not match")
            return
        body = bytes((i * 29 ^ (i >> 3) ^ (i >> 10) ^ (call * 43)) & 255 for i in range(DOWN))
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        self.wfile.write(body)
        self.log_message("call %d: verified %d upload bytes, sent %d download bytes", call, UP, DOWN)


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 8080), Peer) as server:
        server.serve_forever()
