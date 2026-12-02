"""Layer 1: Static pack, manifest, and DDS loading-screen integrity checks."""

import hashlib
import io
import json
import os
import zipfile

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ZIP_PATH = os.path.join(REPO_ROOT, "SCDA_Coop_Maps", "SCDA-Coop-Maps-Pack.zip")
CUSTOM_DDS_DIR = os.path.join(REPO_ROOT, "tools", "scda_port", "custom_loading_screens")
META_PATH = os.path.join(REPO_ROOT, "tools", "scda_port", "map_metadata.json")


def _skip_if_no_zip():
    if not os.path.isfile(ZIP_PATH):
        pytest.skip(f"Pack zip not built: {ZIP_PATH}")


def test_pack_contains_all_42_loading_dds_and_valid_d3d9_format():
    _skip_if_no_zip()
    Image = pytest.importorskip("PIL.Image")

    with open(META_PATH, "r", encoding="utf-8") as f:
        maps = json.load(f)["maps"]

    expected = set()
    for _m, info in maps.items():
        out_name = info["out_name"]
        expected.add(f"data/magma/datapctextures/genloadings/{out_name}_loading_1.dds".replace("pctextures", "pc/textures"))
        expected.add(f"data/magma/datapctextures/genloadings/{out_name}_loading_2.dds".replace("pctextures", "pc/textures"))
        # load_map_coop_*.dds varies by map stem
    with zipfile.ZipFile(ZIP_PATH, "r") as zf:
        names_low = {n.lower(): n for n in zf.namelist()}
        dds_names = [n for n in zf.namelist() if n.lower().endswith(".dds")]
        assert len(dds_names) == 42, f"Expected 42 loading DDS files, found {len(dds_names)}"
        for exp in expected:
            assert exp in names_low, f"Missing expected loading screen {exp} in pack zip"

        for dds_arc in dds_names:
            raw = zf.read(dds_arc)
            assert raw[:4] == b"DDS ", f"{dds_arc}: invalid DDS magic"
            fourcc = raw[84:88]
            assert fourcc != b"DX10", f"{dds_arc}: DX10/BC7 not supported by Chaos Theory D3D9"
            img = Image.open(io.BytesIO(raw))
            w, h = img.size
            assert (w & (w - 1)) == 0 and (h & (h - 1)) == 0, f"{dds_arc}: non-POT size {w}x{h}"
            rgb = img.convert("RGB")
            px = list(rgb.getdata())
            # Compute luminance standard deviation
            lums = [0.299 * r + 0.587 * g + 0.114 * b for r, g, b in px[::16]]
            mean = sum(lums) / len(lums)
            var = sum((v - mean) ** 2 for v in lums) / len(lums)
            assert var ** 0.5 > 10.0, f"{dds_arc}: near-blank luminance std={var**0.5:.2f}"


def test_custom_loading_screens_preserved_in_zip():
    _skip_if_no_zip()
    if not os.path.isdir(CUSTOM_DDS_DIR):
        pytest.skip("No custom_loading_screens directory")
    custom_files = []
    for root, _, files in os.walk(CUSTOM_DDS_DIR):
        for fn in files:
            if fn.lower().endswith(".dds"):
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, CUSTOM_DDS_DIR).replace("\\", "/")
                custom_files.append((rel, full))
    if not custom_files:
        pytest.skip("No custom DDS files to check")

    with zipfile.ZipFile(ZIP_PATH, "r") as zf:
        by_low = {n.lower(): n for n in zf.namelist()}
        for rel, full in custom_files:
            assert rel.lower() in by_low, f"Custom loading screen missing from zip: {rel}"
            disk_sha = hashlib.sha256(open(full, "rb").read()).hexdigest()
            zip_sha = hashlib.sha256(zf.read(by_low[rel.lower()])).hexdigest()
            assert zip_sha == disk_sha, f"Custom loading screen overwritten in zip: {rel}"
