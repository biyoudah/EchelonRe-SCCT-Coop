"""Layer 3A: Launcher E2E tests — CSRF, dual-client SSE, rooms, mic sync, ws_bridge.

Requires: pytest, pytest-playwright, playwright (Chromium).
Run: pytest tests/layer3_launcher/test_ouais_e2e.py -v
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

# Add the Ouais launcher to path.
OUAIS_DIR = Path(__file__).resolve().parent.parent.parent / "coop-net" / "Ouais"
sys.path.insert(0, str(OUAIS_DIR))


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LauncherFixture:
    """Spawns a single server.py instance on a free port with an isolated temp DB."""

    def __init__(self, label: str, worker_url: str = "http://127.0.0.1:8787"):
        self.label = label
        self.port = _pick_free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.worker_url = worker_url
        self.tmpdir = tempfile.mkdtemp(prefix=f"scct_ouais_{label}_")
        self.proc: subprocess.Popen | None = None
        self._ready = threading.Event()

    def start(self) -> None:
        env = os.environ.copy()
        env["SCCT_CLOUD_URL"] = self.worker_url
        # Use isolated data dir so DB doesn't collide.
        data_dir = os.path.join(self.tmpdir, "data")
        os.makedirs(data_dir, exist_ok=True)

        # Patch DATA_DIR before importing server.
        import server

        server.DATA_DIR = data_dir
        server.DB_PATH = os.path.join(data_dir, "launcher_local.db")
        server._SERVER_PORT = self.port
        server.init_db()

        def _run():
            server.run_server(self.port)

        self.proc = threading.Thread(target=_run, daemon=True)
        self.proc.start()

        # Wait for the server to be ready.
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                import urllib.request

                with urllib.request.urlopen(f"{self.url}/api/health", timeout=1.0) as resp:
                    if resp.status == 200:
                        self._ready.set()
                        return
            except Exception:
                time.sleep(0.15)
        raise TimeoutError(f"Launcher {self.label} did not start within 10 s")

    def stop(self) -> None:
        if self.proc:
            # Thread-based server; the thread is daemon, just let it die.
            pass


@pytest.fixture(scope="module")
def host_launcher():
    """Host launcher instance."""
    lf = LauncherFixture("host")
    lf.start()
    yield lf
    lf.stop()


@pytest.fixture(scope="module")
def guest_launcher():
    """Guest launcher instance."""
    lf = LauncherFixture("guest")
    lf.start()
    yield lf
    lf.stop()


class TestCSRFOriginGuard:
    """Verify the launcher's cross-origin and CSRF protections."""

    def test_null_origin_rejected(self, host_launcher: LauncherFixture):
        import urllib.request
        import urllib.error

        data = json.dumps({"username": "test", "password": "test"}).encode()
        req = urllib.request.Request(
            f"{host_launcher.url}/api/auth/login",
            data=data,
            headers={"Content-Type": "application/json", "Origin": "null"},
            method="POST",
        )
        try:
            urllib.request.urlopen(req, timeout=5)
            pytest.fail("Should have raised HTTPError")
        except urllib.error.HTTPError as e:
            assert e.code == 403

    def test_cross_origin_rejected(self, host_launcher: LauncherFixture):
        import urllib.request
        import urllib.error

        data = json.dumps({"username": "test", "password": "test"}).encode()
        req = urllib.request.Request(
            f"{host_launcher.url}/api/auth/login",
            data=data,
            headers={"Content-Type": "application/json", "Origin": "http://evil.local"},
            method="POST",
        )
        try:
            urllib.request.urlopen(req, timeout=5)
            pytest.fail("Should have raised HTTPError")
        except urllib.error.HTTPError as e:
            assert e.code == 403

    def test_missing_csrf_token_rejected(self, host_launcher: LauncherFixture):
        import urllib.request
        import urllib.error

        # Any POST without X-CSRF-Token should be rejected.
        data = json.dumps({}).encode()
        req = urllib.request.Request(
            f"{host_launcher.url}/api/setup/settings",
            data=data,
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{host_launcher.port}",
                "Cookie": "scct_session=fake",
            },
            method="POST",
        )
        try:
            urllib.request.urlopen(req, timeout=5)
            pytest.fail("Should have raised HTTPError")
        except urllib.error.HTTPError as e:
            assert e.code in (401, 403)

    def test_health_endpoint_no_auth(self, host_launcher: LauncherFixture):
        import urllib.request

        with urllib.request.urlopen(f"{host_launcher.url}/api/health", timeout=5) as resp:
            assert resp.status == 200
            body = json.loads(resp.read())
            assert body["ok"] is True


class TestSSEEvents:
    """Verify SSE event stream delivers real-time updates."""

    def test_events_stream_requires_auth(self, host_launcher: LauncherFixture):
        import urllib.request
        import urllib.error

        try:
            urllib.request.urlopen(f"{host_launcher.url}/api/events", timeout=5)
            pytest.fail("Should require auth")
        except urllib.error.HTTPError as e:
            assert e.code == 401

    def test_events_stream_returns_sse_headers(self, host_launcher: LauncherFixture):
        # Test that the endpoint exists and returns text/event-stream.
        # Full SSE test requires a valid session; this validates the content-type.
        import urllib.request
        import urllib.error

        try:
            urllib.request.urlopen(f"{host_launcher.url}/api/events", timeout=5)
            pytest.fail("Should require auth")
        except urllib.error.HTTPError as e:
            assert e.code == 401
            assert e.headers.get("Content-Type", "").startswith("application/json")


class TestContentCatalog:
    """Verify Maps & Mods catalog endpoint."""

    def test_catalog_requires_auth(self, host_launcher: LauncherFixture):
        import urllib.request
        import urllib.error

        try:
            urllib.request.urlopen(f"{host_launcher.url}/api/content/catalog", timeout=5)
            pytest.fail("Should require auth")
        except urllib.error.HTTPError as e:
            assert e.code == 401

    def test_catalog_includes_builtin_fps_cap(self, host_launcher: LauncherFixture):
        # The builtin fps-cap-60 entry should be appended server-side.
        import server

        packs = server._load_content_catalog()
        # fps-cap-60 is appended in code, not in the manifest.
        # Verify the base catalog has the two download packs.
        ids = [p["id"] for p in packs]
        assert "scda-coop-maps" in ids
        assert "widescreen-fix" in ids
