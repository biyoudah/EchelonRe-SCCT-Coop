"""Layer 1: PE section parity & hook prologue anchor checks for Retail & Ubisoft Connect."""

import hashlib
import os
import struct

import pytest

RETAIL_EXE = r"D:\Jeux\Tom Clancys Splinter Cell Chaos Theory\System\splintercell3.exe"
UBI_EXE = r"D:\Games\Splinter Cell Chaos Theory\System\splintercell3.exe"

EXPECTED_ANCHORS = {
    0x301BF0: bytes.fromhex("81ECC401000053558BD9"),  # kRvaCoopDispatchIsAvailable
    0x302580: bytes.fromhex("538B5C240855568BF157"),  # kRvaCoopDispatchInitInteract
    0x304170: bytes.fromhex("A008F1221183EC48A801"),  # kRvaENpcZoneGetDescription
    0x30EE40: bytes.fromhex("51558BE9568BB5B80200"),  # kRvaSpeechDispatcherTrigger
    0x31F060: bytes.fromhex("538B5C2408568BF1"),  # kRvaBarkFArrayCopy
    0x31F3F0: bytes.fromhex("558B6C240C568B74240C"),  # kRvaBarkFillSounds
}


def _read_pe_sections(path):
    raw = open(path, "rb").read()
    e_lfanew = struct.unpack_from("<I", raw, 0x3C)[0]
    nsec = struct.unpack_from("<H", raw, e_lfanew + 6)[0]
    opthdr = struct.unpack_from("<H", raw, e_lfanew + 20)[0]
    sec_off = e_lfanew + 24 + opthdr
    secs = {}
    for i in range(nsec):
        o = sec_off + i * 40
        nm = raw[o : o + 8].rstrip(b"\x00").decode("ascii", errors="replace")
        vsz, va, rsz, ra = struct.unpack_from("<IIII", raw, o + 8)
        secs[nm] = (va, vsz, ra, rsz, raw[ra : ra + min(vsz, rsz)])
    return raw, secs


def _rva_bytes(secs, rva, n):
    for va, vsz, _ra, _rsz, data in secs.values():
        if va <= rva < va + len(data):
            off = rva - va
            return data[off : off + n]
    return b""


def test_retail_and_ubi_pe_parity_and_anchors():
    if not os.path.isfile(RETAIL_EXE) or not os.path.isfile(UBI_EXE):
        pytest.skip("Both Retail and Ubi executables required")
    _, s_ret = _read_pe_sections(RETAIL_EXE)
    _, s_ubi = _read_pe_sections(UBI_EXE)

    for sec in (".text", ".rdata", ".data"):
        h_ret = hashlib.sha256(s_ret[sec][4]).hexdigest()
        h_ubi = hashlib.sha256(s_ubi[sec][4]).hexdigest()
        assert h_ret == h_ubi, f"Section {sec} differs between Retail and Ubisoft Connect"

    for rva, exp in EXPECTED_ANCHORS.items():
        got_ret = _rva_bytes(s_ret, rva, len(exp))
        got_ubi = _rva_bytes(s_ubi, rva, len(exp))
        assert got_ret == exp, f"Retail anchor mismatch at RVA {rva:#x}: {got_ret.hex()}"
        assert got_ubi == exp, f"Ubi anchor mismatch at RVA {rva:#x}: {got_ubi.hex()}"
