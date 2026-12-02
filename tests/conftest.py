"""Shared pytest fixtures for reversible INI/install state and repo paths."""

import hashlib
import os
import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RETAIL_DIR = r"D:\Jeux\Tom Clancys Splinter Cell Chaos Theory"
UBI_DIR = r"D:\Games\Splinter Cell Chaos Theory"
RETAIL_EXE = os.path.join(RETAIL_DIR, "System", "splintercell3.exe")
UBI_EXE = os.path.join(UBI_DIR, "System", "splintercell3.exe")
INSTALL_DIRS = [RETAIL_DIR, UBI_DIR]
BUILD_RELEASE_DIR = os.path.join(REPO_ROOT, "coop-net", "build", "Release")
CONTENT_MANIFEST_PATH = os.path.join(REPO_ROOT, "content-manifest.json")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _reversible_ini_for_dir(game_dir: str, label: str):
    ini_path = os.path.join(game_dir, "System", "SplinterCell3.ini")
    exe_path = os.path.join(game_dir, "System", "splintercell3.exe")
    if not os.path.isfile(ini_path):
        pytest.skip(f"{label} install not present")
    with open(ini_path, "rb") as f:
        orig_ini = f.read()
    orig_exe_sha = None
    if os.path.isfile(exe_path):
        with open(exe_path, "rb") as f:
            orig_exe_sha = sha256_bytes(f.read())
    try:
        yield ini_path
    finally:
        with open(ini_path, "wb") as f:
            f.write(orig_ini)
        if orig_exe_sha is not None:
            with open(exe_path, "rb") as f:
                assert sha256_bytes(f.read()) == orig_exe_sha


@pytest.fixture
def reversible_retail_ini():
    """Snapshot and restore Retail SplinterCell3.ini and verify exe integrity."""
    yield from _reversible_ini_for_dir(RETAIL_DIR, "Retail")


@pytest.fixture
def reversible_ubi_ini():
    """Snapshot and restore Ubisoft Connect SplinterCell3.ini and verify exe integrity."""
    yield from _reversible_ini_for_dir(UBI_DIR, "Ubisoft Connect")


@pytest.fixture(params=[("Retail", RETAIL_DIR), ("Ubisoft", UBI_DIR)], ids=["retail", "ubi"])
def reversible_ini(request):
    """Snapshot and restore SplinterCell3.ini for each available install."""
    label, game_dir = request.param
    yield from _reversible_ini_for_dir(game_dir, label)
