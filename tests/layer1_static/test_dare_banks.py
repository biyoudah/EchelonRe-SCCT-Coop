"""Layer 1: Static DareAudio SM0/LM0/SS0/LS0 presence checks.

SCDA_MAPS.* holds only the 14 scda_* banks. Stock MAPS.* / STREAM.* stay
untouched. SCDA_STREAM.* is the retail stream plus the appended PCM, so it
is larger than stock.
"""

import os
import struct

import pytest

INSTALLS = [
    r"D:\Jeux\Tom Clancys Splinter Cell Chaos Theory",
    r"D:\Games\Splinter Cell Chaos Theory",
]
SCDA_MAPS = [
    "scda_ice_a", "scda_ice_b", "scda_ice_c", "scda_ice_d", "scda_ice_e",
    "scda_pris_a", "scda_pris_b", "scda_pris_c", "scda_pris_d", "scda_pris_e",
    "scda_kin_a", "scda_kin_b", "scda_kin_c", "scda_kin_f",
]


def _bank_names(path):
    with open(path, "rb") as f:
        ver_a, ver_b, dir_off, count = struct.unpack("<HHII", f.read(12))
        del ver_a, ver_b
        f.seek(dir_off)
        names = []
        for _ in range(count):
            rec = f.read(0x34)
            if len(rec) < 0x34:
                break
            names.append(rec[0x10:0x30].split(b"\x00", 1)[0].decode("latin1"))
    return names


@pytest.mark.parametrize("game_dir", INSTALLS)
def test_scda_sound_banks_present_and_superset(game_dir):
    if not os.path.isdir(game_dir):
        pytest.skip(f"Install missing: {game_dir}")
    snd = os.path.join(game_dir, "Data", "Sounds")
    stock_sm = os.path.join(snd, "MAPS.SM0")
    scda_sm = os.path.join(snd, "SCDA_MAPS.SM0")
    stock_ss = os.path.join(snd, "STREAM.SS0")
    scda_ss = os.path.join(snd, "SCDA_STREAM.SS0")
    assert os.path.isfile(stock_sm) and os.path.isfile(stock_ss)
    assert os.path.isfile(scda_sm) and os.path.isfile(scda_ss)
    assert os.path.getsize(scda_ss) > os.path.getsize(stock_ss)
    names = _bank_names(scda_sm)
    assert "Fix" in names and "menu" in names and [n for n in names if n not in ("Fix", "menu")] == SCDA_MAPS, names
    with open(scda_sm, "rb") as f:
        _, _, d_off, d_cnt = struct.unpack("<HHII", f.read(12))
        f.seek(d_off)
        recs = [struct.unpack("<IIII", f.read(0x34)[:16]) for _ in range(d_cnt)]
    fix_flag, _, fix_off, fix_sz = recs[0]
    assert fix_flag == 1, f"Expected Fix flag=1 in {scda_sm}, got {fix_flag}"
    assert recs[1][2] - (fix_off + fix_sz) > 30_000_000, "Fix resident PCM gap missing in SCDA_MAPS.SM0"
    stock_names = [n.lower() for n in _bank_names(stock_sm)]
    assert all(not n.startswith("scda_") for n in stock_names)

    lang_dirs = [
        d for d in os.listdir(snd)
        if os.path.isdir(os.path.join(snd, d))
        and os.path.isfile(os.path.join(snd, d, "MAPS.LM0"))
        and os.path.isfile(os.path.join(snd, d, "STREAM.LS0"))
    ]
    assert lang_dirs, f"No language sound directories found in {snd}"
    for ld in lang_dirs:
        ldir = os.path.join(snd, ld)
        assert os.path.getsize(os.path.join(ldir, "SCDA_STREAM.LS0")) >= os.path.getsize(os.path.join(ldir, "STREAM.LS0"))
        lm_names = _bank_names(os.path.join(ldir, "SCDA_MAPS.LM0"))
        assert "Fix" in lm_names and "menu" in lm_names and [n for n in lm_names if n not in ("Fix", "menu")] == SCDA_MAPS, lm_names
        lang_stock = [n.lower() for n in _bank_names(os.path.join(ldir, "MAPS.LM0"))]
        assert all(not n.startswith("scda_") for n in lang_stock)
