"""Layer 1: M3-gated static validation for PS2 Double Agent bonus level (ps2_b04_ship)."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools", "scda_port"))

import convert_package as cp  # noqa: E402

RETAIL_DIR = r"D:\Jeux\Tom Clancys Splinter Cell Chaos Theory"
UBI_DIR = r"D:\Games\Splinter Cell Chaos Theory"
INSTALLS = [RETAIL_DIR, UBI_DIR]

EXPECT_M3 = os.environ.get("SCCT_EXPECT_M3", "").strip() == "1"
RETAIL_SCL = os.path.join(RETAIL_DIR, "Data", "Maps", "ps2_b04_ship.scl")
RETAIL_ROT = os.path.join(RETAIL_DIR, "System", "MapRotation.ini")


def _m3_ready() -> bool:
    if not os.path.isfile(RETAIL_SCL) or not os.path.isfile(RETAIL_ROT):
        return False
    txt = Path(RETAIL_ROT).read_text(encoding="latin1", errors="replace")
    return bool(re.search(r'(?im)^\s*MissionSP\[11\]\s*=\s*"?ps2_b04_ship"?\s*$', txt))


pytestmark = [
    pytest.mark.m3,
    pytest.mark.skipif(
        not EXPECT_M3 and not _m3_ready(),
        reason="M3 ps2_b04_ship.scl / MissionSP[11] not yet built (set SCCT_EXPECT_M3=1 to enforce)",
    ),
]


def test_ps2_b04_ship_package_and_rotation_valid():
    """Verify ps2_b04_ship.scl is valid PC Lic=124 and MissionSP[11] is registered."""
    found_any = False
    for game_dir in INSTALLS:
        if not os.path.isdir(game_dir):
            continue
        scl = os.path.join(game_dir, "Data", "Maps", "ps2_b04_ship.scl")
        rot = os.path.join(game_dir, "System", "MapRotation.ini")
        assert os.path.isfile(scl), f"Missing M3 map package: {scl}"
        assert os.path.isfile(rot), f"Missing MapRotation.ini: {rot}"

        rot_txt = Path(rot).read_text(encoding="latin1", errors="replace")
        assert re.search(r'(?im)^\s*MissionSP\[11\]\s*=\s*"?ps2_b04_ship"?\s*$', rot_txt), (
            f"MissionSP[11]=\"ps2_b04_ship\" missing in {rot}"
        )

        pk = cp.PackageData(path=scl)
        assert pk.fv == 100 and pk.lv == 124, f"Unexpected package versions fv={pk.fv}, lv={pk.lv}"
        assert any(pk.exp_cls_name(e).lower() == "level" and e["data"] for e in pk.exps), (
            f"{scl} missing serialized Level export"
        )
        found_any = True

    assert found_any, "No target install directory found for M3 verification"
