"""Layer 1: Static R4 hard constraints, deploy parity, and F1 BarkBank checks.

Read-only verification against repo artifacts and local installs. Never modifies
any game install or launches splintercell3.exe.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools", "scda_port"))

import convert_package as cp  # noqa: E402

RETAIL_DIR = r"D:\Jeux\Tom Clancys Splinter Cell Chaos Theory"
UBI_DIR = r"D:\Games\Splinter Cell Chaos Theory"
INSTALLS = [RETAIL_DIR, UBI_DIR]

BUILD_RELEASE_DIR = os.path.join(REPO_ROOT, "coop-net", "build", "Release")
OUAIS_MOD_DIR = os.path.join(REPO_ROOT, "coop-net", "Ouais", "mod")
CONTENT_MANIFEST_PATH = os.path.join(REPO_ROOT, "content-manifest.json")
PACK_ZIP_PATH = os.path.join(REPO_ROOT, "SCDA_Coop_Maps", "SCDA-Coop-Maps-Pack.zip")
CONV_ROOT = os.path.join(REPO_ROOT, "SCDA_Coop_Maps", "converted")
DLLMAIN_CPP = os.path.join(REPO_ROOT, "coop-net", "src", "dllmain.cpp")
SERVER_PY = os.path.join(REPO_ROOT, "coop-net", "Ouais", "server.py")

SCDA_MAPS = [
    "scda_ice_a", "scda_ice_b", "scda_ice_c", "scda_ice_d", "scda_ice_e",
    "scda_pris_a", "scda_pris_b", "scda_pris_c", "scda_pris_d", "scda_pris_e",
    "scda_kin_a", "scda_kin_b", "scda_kin_c", "scda_kin_f",
]
CUT_MAPS = ("scda_ice_c", "scda_ice_d", "scda_kin_f")

RETAIL_EXE_MD5 = "9a65e326df1b273ce24eae904beabfb2"
UBI_EXE_MD5S = {
    "33c0951a4a80f2a97daf3e302c534232",
    "bdb03019c08a0e1ca82fbbd7fc932a0c",
}
NPC_BARK_CLASSES = {
    "eaigenericnpc",
    "eexperienced",
    "edisplacesoldier",
    "eelite",
    "ecivilian",
    "enorthkoreansoldier",
    "einexperienced",
}


def _file_hash(path: str, algo: str = "sha256", max_bytes: int | None = None) -> str:
    h = hashlib.new(algo)
    remaining = max_bytes
    with open(path, "rb") as f:
        while True:
            chunk_sz = 1 << 20
            if remaining is not None:
                if remaining <= 0:
                    break
                chunk_sz = min(chunk_sz, remaining)
            buf = f.read(chunk_sz)
            if not buf:
                break
            h.update(buf)
            if remaining is not None:
                remaining -= len(buf)
    return h.hexdigest().lower()


def _strip_cpp_comments_and_literals(src: str) -> str:
    """Strip C++ // comments, /* */ block comments, and string/char literals before brace/signature scans."""
    out: list[str] = []
    i = 0
    n = len(src)
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and src[i] != "\n":
                i += 1
            out.append(" ")
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (src[i] == "*" and src[i + 1] == "/"):
                if src[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            out.append(" ")
            continue
        if ch == '"' or ch == "'":
            quote = ch
            out.append(quote)
            i += 1
            while i < n:
                c = src[i]
                if c == "\\":
                    i += 2
                    continue
                if c == quote:
                    i += 1
                    break
                if c == "\n":
                    out.append("\n")
                i += 1
            out.append(quote)
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _extract_cpp_function(src: str, signature_substr: str) -> str:
    cleaned = _strip_cpp_comments_and_literals(src)
    idx = cleaned.find(signature_substr)
    assert idx != -1, f"Could not find '{signature_substr}' in dllmain.cpp"
    brace_start = cleaned.find("{", idx)
    assert brace_start != -1, f"Missing opening brace for '{signature_substr}'"
    depth = 0
    for pos in range(brace_start, len(cleaned)):
        ch = cleaned[pos]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return cleaned[idx : pos + 1]
    raise AssertionError(f"Unbalanced braces for '{signature_substr}'")


@pytest.mark.parametrize("game_dir", INSTALLS)
def test_splintercell3_ini_startup_fullscreen_true(game_dir: str):
    """R4: Both installs' System/SplinterCell3.ini must keep StartupFullscreen=True."""
    if not os.path.isdir(game_dir):
        pytest.skip(f"Install missing: {game_dir}")
    ini_path = os.path.join(game_dir, "System", "SplinterCell3.ini")
    assert os.path.isfile(ini_path), f"Missing SplinterCell3.ini: {ini_path}"
    raw = Path(ini_path).read_text(encoding="latin1", errors="replace")
    matches = re.findall(r"(?im)^\s*StartupFullscreen\s*=\s*(\S+)", raw)
    assert matches, f"StartupFullscreen key missing in {ini_path}"
    assert any(m.strip().lower() == "true" for m in matches), (
        f"Expected StartupFullscreen=True in {ini_path}, got {matches}"
    )


def test_no_backbuffer_size_override_in_d3d9_hooks():
    """R4: D3D9 CreateDevice/Reset helpers must never override dpp->BackBufferWidth/Height."""
    assert os.path.isfile(DLLMAIN_CPP), f"Missing {DLLMAIN_CPP}"
    src = Path(DLLMAIN_CPP).read_text(encoding="utf-8", errors="replace")
    for fn_sig in (
        "void ApplyForcedWindowedPP(",
        "Hook_Reset(",
        "Hook_CreateDevice(",
    ):
        body = _extract_cpp_function(src, fn_sig)
        no_block_comments = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
        code_only = "\n".join(line.split("//", 1)[0] for line in no_block_comments.splitlines())
        assert "BackBufferWidth" not in code_only, f"Forbidden BackBufferWidth reference in {fn_sig}"
        assert "BackBufferHeight" not in code_only, f"Forbidden BackBufferHeight reference in {fn_sig}"


def test_cut_maps_no_fabricated_vscda_patterns():
    """R4: Cut maps (scda_ice_c, scda_ice_d, scda_kin_f) must NOT fabricate Vscda_* classes."""
    checked_any = False

    if os.path.isfile(PACK_ZIP_PATH):
        with zipfile.ZipFile(PACK_ZIP_PATH, "r") as zf:
            names_low = {n.lower(): n for n in zf.namelist()}
            for m in CUT_MAPS:
                arc = f"system/{m}_pat.u"
                if arc in names_low:
                    checked_any = True
                    pk = cp.PackageData(raw=zf.read(names_low[arc]))
                    v_names = [n for n, _ in pk.names if n.lower() == f"v{m}"]
                    v_exps = [cp.PackageData.name_str(pk, e["nm"]) for e in pk.exps if pk.name_str(e["nm"]).lower() == f"v{m}"]
                    assert not v_names and not v_exps, f"Fabricated V{m} found in zip {arc}"

    for game_dir in INSTALLS:
        if not os.path.isdir(game_dir):
            continue
        for m in CUT_MAPS:
            pat_path = os.path.join(game_dir, "System", f"{m}_pat.u")
            if os.path.isfile(pat_path):
                checked_any = True
                pk = cp.PackageData(path=pat_path)
                v_names = [n for n, _ in pk.names if n.lower() == f"v{m}"]
                v_exps = [pk.name_str(e["nm"]) for e in pk.exps if pk.name_str(e["nm"]).lower() == f"v{m}"]
                assert not v_names and not v_exps, f"Fabricated V{m} found in {pat_path}"

    if not checked_any:
        pytest.skip("No cut-map *_pat.u archives present to inspect")


def test_stock_exe_and_banks_unmodified():
    """R4: Stock splintercell3.exe, MAPS.*, and STREAM.* must remain untouched in both installs."""
    present_installs = [d for d in INSTALLS if os.path.isdir(d)]
    if not present_installs:
        pytest.skip("No game installs present")

    retail_exe = os.path.join(RETAIL_DIR, "System", "splintercell3.exe")
    if os.path.isfile(retail_exe):
        assert _file_hash(retail_exe, "md5") == RETAIL_EXE_MD5, "Retail splintercell3.exe MD5 modified!"
        orig_exe = os.path.join(RETAIL_DIR, "System", "splintercell3_o.exe")
        if os.path.isfile(orig_exe):
            assert _file_hash(retail_exe) == _file_hash(orig_exe), "Retail splintercell3.exe differs from splintercell3_o.exe"

    ubi_exe = os.path.join(UBI_DIR, "System", "splintercell3.exe")
    if os.path.isfile(ubi_exe):
        assert _file_hash(ubi_exe, "md5") in UBI_EXE_MD5S, "Ubisoft splintercell3.exe MD5 modified!"
        orig_exe = os.path.join(UBI_DIR, "System", "splintercell3_o.exe")
        if os.path.isfile(orig_exe):
            assert _file_hash(ubi_exe) == _file_hash(orig_exe), "Ubisoft splintercell3.exe differs from splintercell3_o.exe"

    for game_dir in present_installs:
        snd = os.path.join(game_dir, "Data", "Sounds")
        ss0 = os.path.join(snd, "STREAM.SS0")
        scda_ss0 = os.path.join(snd, "SCDA_STREAM.SS0")
        if os.path.isfile(ss0) and os.path.isfile(scda_ss0):
            ss0_sz = os.path.getsize(ss0)
            assert _file_hash(scda_ss0, max_bytes=ss0_sz) == _file_hash(ss0), (
                f"{game_dir}: SCDA_STREAM.SS0 prefix does not match stock STREAM.SS0"
            )
        for lang in ("int", "org"):
            ls0 = os.path.join(snd, lang, "STREAM.LS0")
            scda_ls0 = os.path.join(snd, lang, "SCDA_STREAM.LS0")
            if os.path.isfile(ls0) and os.path.isfile(scda_ls0):
                ls0_sz = os.path.getsize(ls0)
                assert _file_hash(scda_ls0, max_bytes=ls0_sz) == _file_hash(ls0), (
                    f"{game_dir}: {lang}/SCDA_STREAM.LS0 prefix does not match stock STREAM.LS0"
                )

    if os.path.isdir(RETAIL_DIR) and os.path.isdir(UBI_DIR):
        for rel in (
            os.path.join("Data", "Sounds", "MAPS.SM0"),
            os.path.join("Data", "Sounds", "STREAM.SS0"),
            os.path.join("Data", "Sounds", "int", "MAPS.LM0"),
            os.path.join("Data", "Sounds", "int", "STREAM.LS0"),
        ):
            r_p = os.path.join(RETAIL_DIR, rel)
            u_p = os.path.join(UBI_DIR, rel)
            if os.path.isfile(r_p) and os.path.isfile(u_p):
                assert _file_hash(r_p) == _file_hash(u_p), f"Stock bank mismatch between Retail and Ubi: {rel}"


def test_deployed_dll_launcher_and_pack_parity():
    """F2: Deployed DLL/launcher/pack/MapRotation in both installs match Release & content-manifest.json."""
    assert os.path.isfile(CONTENT_MANIFEST_PATH), f"Missing {CONTENT_MANIFEST_PATH}"
    manifest = json.loads(Path(CONTENT_MANIFEST_PATH).read_text(encoding="utf-8"))
    scda_entry = next((p for p in manifest.get("packs", []) if p.get("id") == "scda-coop-maps"), None)
    assert scda_entry is not None, "scda-coop-maps missing from content-manifest.json"
    manifest_sha = str(scda_entry.get("sha256", "")).lower()
    assert len(manifest_sha) == 64

    assert os.path.isfile(PACK_ZIP_PATH), f"Missing required F2 pack zip: {PACK_ZIP_PATH}"
    assert _file_hash(PACK_ZIP_PATH) == manifest_sha, (
        "SCDA-Coop-Maps-Pack.zip SHA-256 differs from content-manifest.json"
    )

    assert os.path.isfile(SERVER_PY), f"Missing {SERVER_PY}"
    srv_txt = Path(SERVER_PY).read_text(encoding="utf-8", errors="replace")
    m = re.search(
        r'"id":\s*"scda-coop-maps".*?"sha256":\s*"([0-9a-f]{64})"',
        srv_txt,
        flags=re.S,
    )
    assert m, "Could not locate scda-coop-maps fallback sha256 in server.py"
    assert m.group(1).lower() == manifest_sha, (
        f"server.py DEFAULT_CONTENT_CATALOG sha256 ({m.group(1)}) out of sync with content-manifest.json ({manifest_sha})"
    )

    rel_dll = os.path.join(BUILD_RELEASE_DIR, "ScctCoopNet.dll")
    rel_launch = os.path.join(BUILD_RELEASE_DIR, "scct-coop-launch.exe")
    assert os.path.isfile(rel_dll), f"Missing required F2 Release DLL: {rel_dll}"
    assert os.path.isfile(rel_launch), f"Missing required F2 Release launcher: {rel_launch}"
    dll_sha = _file_hash(rel_dll)
    launch_sha = _file_hash(rel_launch)

    assert os.path.isdir(OUAIS_MOD_DIR), f"Missing required F2 Ouais/mod dir: {OUAIS_MOD_DIR}"
    mod_dll = os.path.join(OUAIS_MOD_DIR, "ScctCoopNet.dll")
    mod_launch = os.path.join(OUAIS_MOD_DIR, "scct-coop-launch.exe")
    assert os.path.isfile(mod_dll), f"Missing required F2 Ouais/mod DLL: {mod_dll}"
    assert os.path.isfile(mod_launch), f"Missing required F2 Ouais/mod launcher: {mod_launch}"
    assert _file_hash(mod_dll) == dll_sha, "coop-net/Ouais/mod/ScctCoopNet.dll out of sync with Release"
    assert _file_hash(mod_launch) == launch_sha, "coop-net/Ouais/mod/scct-coop-launch.exe out of sync with Release"

    for game_dir in INSTALLS:
        if not os.path.isdir(game_dir):
            continue
        inst_dll = os.path.join(game_dir, "System", "ScctCoopNet.dll")
        inst_launch = os.path.join(game_dir, "System", "scct-coop-launch.exe")
        assert os.path.isfile(inst_dll), f"Missing deployed DLL: {inst_dll}"
        assert os.path.isfile(inst_launch), f"Missing deployed launcher: {inst_launch}"
        assert _file_hash(inst_dll) == dll_sha, f"Deployed ScctCoopNet.dll stale in {game_dir}"
        assert _file_hash(inst_launch) == launch_sha, f"Deployed scct-coop-launch.exe stale in {game_dir}"

    for game_dir in INSTALLS:
        if not os.path.isdir(game_dir):
            continue
        assert os.path.isfile(os.path.join(game_dir, "System", "SCDA_Classes.u")), f"Missing SCDA_Classes.u in {game_dir}"
        assert os.path.isfile(os.path.join(game_dir, "System", "Localization", "scda_override.int")), (
            f"Missing scda_override.int in {game_dir}"
        )
        for m_name in SCDA_MAPS:
            scl = os.path.join(game_dir, "Data", "Maps", f"{m_name}.scl")
            assert os.path.isfile(scl), f"Missing deployed map {scl}"
        rot_ini = os.path.join(game_dir, "System", "MapRotation.ini")
        assert os.path.isfile(rot_ini), f"Missing {rot_ini}"
        rot_txt = Path(rot_ini).read_text(encoding="latin1", errors="replace")
        for idx, m_name in enumerate(SCDA_MAPS, start=7):
            assert re.search(rf'(?im)^\s*MissionCoop\[{idx}\]\s*=\s*"?{re.escape(m_name)}"?\s*$', rot_txt), (
                f"{rot_ini}: missing MissionCoop[{idx}]={m_name}"
            )


def _check_scl_barkbank(pk: cp.PackageData, label: str) -> None:
    for e in pk.exps:
        if not e["data"]:
            continue
        cls_low = pk.exp_cls_name(e).lower()
        if cls_low not in NPC_BARK_CLASSES:
            continue
        d = e["data"]
        sf_end = cp._get_actor_prop_offset(d)
        spans, _, _ = cp.parse_prop_spans(pk.names, d[sf_end:])
        for nm, p_start, p_end in spans:
            if nm.lower() == "barkbank":
                _, info_off = cp.rp.read_ci(d, sf_end + p_start)
                pt = d[info_off] & 0x0F
                assert pt == 1, (
                    f"{label}: {pk.name_str(e['nm'])} ({cls_low}) BarkBank property type pt={pt} != 1 (ByteProperty)"
                )
                assert (p_end - p_start) >= 3, (
                    f"{label}: {pk.name_str(e['nm'])} ({cls_low}) truncated BarkBank span ({p_end - p_start} B)"
                )
                bark_val = d[sf_end + p_end - 1]
                assert bark_val < 9, (
                    f"{label}: {pk.name_str(e['nm'])} ({cls_low}) has BarkBank={bark_val} >= 9 (triggers 0x31f0e7)"
                )


def test_all_14_maps_npc_barkbank_lt_9():
    """F1: Every NPC actor across all 14 SCDA maps (staged, zipped, deployed) must have BarkBank < 9."""
    checked = 0

    for m_name in SCDA_MAPS:
        staged_scl = os.path.join(CONV_ROOT, m_name, "Data", "Maps", f"{m_name}.scl")
        if os.path.isfile(staged_scl):
            _check_scl_barkbank(cp.PackageData(path=staged_scl), f"staged/{m_name}.scl")
            checked += 1

    if os.path.isfile(PACK_ZIP_PATH):
        with zipfile.ZipFile(PACK_ZIP_PATH, "r") as zf:
            names_low = {n.lower(): n for n in zf.namelist()}
            for m_name in SCDA_MAPS:
                arc = f"data/maps/{m_name}.scl"
                if arc in names_low:
                    _check_scl_barkbank(cp.PackageData(raw=zf.read(names_low[arc])), f"zip/{m_name}.scl")
                    checked += 1

    for game_dir in INSTALLS:
        if not os.path.isdir(game_dir):
            continue
        for m_name in SCDA_MAPS:
            scl_path = os.path.join(game_dir, "Data", "Maps", f"{m_name}.scl")
            if os.path.isfile(scl_path):
                _check_scl_barkbank(cp.PackageData(path=scl_path), f"{game_dir}/{m_name}.scl")
                checked += 1

    if checked == 0:
        pytest.skip("No converted/deployed SCDA .scl maps available")
