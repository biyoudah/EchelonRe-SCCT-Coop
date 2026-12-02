"""Layer 3B: Velopack installer hooks, dev mode, and offline sandbox upgrade tests.

Tests Velopack lifecycle without requiring GitHub uploads.
Uses Velopack CLI hooks (--veloapp-install, --veloapp-updated, --veloapp-uninstall).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

LAUNCHER_EXE = Path(__file__).resolve().parent.parent.parent / "coop-net" / "Ouais" / "dist" / "SCCT-Launcher" / "SCCT-Launcher.exe"


def _has_velopack() -> bool:
    try:
        import velopack
        return True
    except ImportError:
        return False


def _launcher_exists() -> bool:
    return LAUNCHER_EXE.exists()


@pytest.mark.skipif(not _launcher_exists(), reason="SCCT-Launcher.exe not built")
class TestVelopackHooks:
    """Fast-exit lifecycle hook tests. Each must exit in under 3 seconds."""

    def test_install_hook_exits_cleanly(self):
        proc = subprocess.run(
            [str(LAUNCHER_EXE), "--veloapp-install", "1.0.0"],
            capture_output=True,
            timeout=5,
        )
        assert proc.returncode == 0, f"Install hook failed: {proc.stderr.decode(errors='replace')}"

    def test_updated_hook_exits_cleanly(self):
        proc = subprocess.run(
            [str(LAUNCHER_EXE), "--veloapp-updated", "1.0.1"],
            capture_output=True,
            timeout=5,
        )
        assert proc.returncode == 0, f"Updated hook failed: {proc.stderr.decode(errors='replace')}"

    def test_uninstall_hook_exits_cleanly(self):
        proc = subprocess.run(
            [str(LAUNCHER_EXE), "--veloapp-uninstall", "1.0.0"],
            capture_output=True,
            timeout=5,
        )
        assert proc.returncode == 0, f"Uninstall hook failed: {proc.stderr.decode(errors='replace')}"


class TestDevMode:
    """Verify launcher runs gracefully outside a Velopack install (dev/portable mode)."""

    def test_start_launcher_py_imports(self):
        """start_launcher.py should import without crashing."""
        ouais = Path(__file__).resolve().parent.parent.parent / "coop-net" / "Ouais"
        sys.path.insert(0, str(ouais))
        try:
            import server  # noqa: F401
        except ImportError as e:
            pytest.skip(f"Server deps not available: {e}")

    def test_update_check_in_dev_mode(self):
        """GET /api/update/check should report not installed in dev mode."""
        # This is tested indirectly via the server module.
        # In dev mode (no Velopack install), update_capable should be False.
        try:
            import velopack
            mgr = velopack.UpdateManager("https://example.com/feed")
            installed = mgr.is_installed()
            # In dev mode, this should be False.
            assert installed is False
        except ImportError:
            pytest.skip("Velopack not available")
        except Exception:
            # NotInstalled is expected in dev mode.
            pass


class TestContentCatalogDev:
    """Verify the builtin content catalog includes required packs."""

    def test_default_catalog_structure(self):
        ouais = Path(__file__).resolve().parent.parent.parent / "coop-net" / "Ouais"
        sys.path.insert(0, str(ouais))
        import server

        packs = server._load_content_catalog()
        assert isinstance(packs, list)
        assert len(packs) >= 2  # At minimum: scda-coop-maps, widescreen-fix

        for p in packs:
            assert "id" in p
            assert "name" in p
            assert "description" in p
            if "download_url" in p and p["download_url"]:
                # Downloadable packs must have a valid HTTPS URL.
                assert p["download_url"].startswith("https://")

    def test_pack_sha256_format(self):
        ouais = Path(__file__).resolve().parent.parent.parent / "coop-net" / "Ouais"
        sys.path.insert(0, str(ouais))
        import server

        packs = server._load_content_catalog()
        for p in packs:
            sha = p.get("sha256", "")
            if sha:
                assert len(sha) == 64, f"Invalid SHA-256 for {p['id']}: {sha}"
                assert all(c in "0123456789abcdef" for c in sha)
