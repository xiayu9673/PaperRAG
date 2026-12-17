"""Exercise AppKit and WebKit against an isolated, in-memory snapshot."""
import platform
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


class _Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            body = b'<a target="_blank" rel="noopener noreferrer" href="/api/file/snapshot">preview</a>'
        elif self.path == "/api/health":
            body = b'{"app":"Paper RAG Studio","ok":true,"config_path":"/fixture/config.toml"}'
        elif self.path == "/api/file/snapshot":
            body = b"<title>Snapshot</title><p>Test</p>"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.mark.skipif(sys.platform != "darwin" or int(platform.mac_ver()[0].split(".")[0]) < 12,
                    reason="requires native macOS Studio")
def test_snapshot_window_lifecycle(tmp_path):
    # Run the real NSTask path without starting a second backend or reading the user's data.
    helper = tmp_path / "PaperRAGStudio"
    helper.write_text('#!/bin/sh\n[ -f "$0.wrong" ] && exit 2\n[ "$1" = "--ensure-backend" ] && [ ! -f "$0.fail" ]\n')
    helper.chmod(0o700)
    binary = tmp_path / "window_test"
    source = Path(__file__).with_name("macos_window_lifecycle.m")
    subprocess.run(["xcrun", "clang", "-fobjc-arc", "-O2", "-mmacosx-version-min=12.0",
                    "-framework", "Cocoa", "-framework", "WebKit", str(source), "-o", str(binary)],
                   check=True)
    with ThreadingHTTPServer(("127.0.0.1", 0), _Fixture) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            subprocess.run([str(binary), f"http://127.0.0.1:{server.server_port}/", str(helper)],
                           check=True, timeout=60)
            assert (tmp_path / "completed").is_file(), "Studio exited before completing recovery"
        finally:
            server.shutdown()
            thread.join()
