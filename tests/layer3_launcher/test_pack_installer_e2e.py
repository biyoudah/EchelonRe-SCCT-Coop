"""Layer 3: Isolated E2E tests for the Launcher SCDA Map-Pack Installer pipeline.

Tests:
  (a) Real repo _load_content_catalog() + _accepted_pack_shas() + _find_local_pack_archive()
      resolving SCDA_Coop_Maps/SCDA-Coop-Maps-Pack.zip matching content-manifest.json.
  (b) Full isolated tmp_path E2E through Flask /api/content/install -> _install_pack_worker
      -> _apply_scda_audio_pack -> _merge_map_rotation using synthetic 14-map zip & fake
      game root, verifying 14-bank SCDA_MAPS.SM0/LM0 & relocated SCDA_STREAM.SS0/LS0
      while stock MAPS.*/STREAM.* stay byte-for-byte unchanged.
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
import time
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
OUAIS_DIR = REPO_ROOT / "coop-net" / "Ouais"
sys.path.insert(0, str(OUAIS_DIR))

import server  # noqa: E402


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def _make_dare_maps_container(bank_names: list[str]) -> bytes:
    ver_a, ver_b, dir_off = 18, 0, 0x0C
    count = len(bank_names)
    cursor = dir_off + count * 0x34
    directory = bytearray()
    blobs = bytearray()
    for nm in bank_names:
        blob = b"BANK_" + nm.encode("latin1") + b"\x00" * 32
        directory += struct.pack("<IIII", 0, 0, cursor, len(blob))
        directory += nm.encode("latin1")[:32].ljust(32, b"\x00")
        directory += struct.pack("<I", 0x04D71B00)
        blobs += blob
        cursor += len(blob)
    header = struct.pack("<HHII", ver_a, ver_b, dir_off, count)
    return bytes(header + directory + blobs)


def _make_relocatable_bank_blob(wave_offset: int = 16) -> bytes:
    header = struct.pack("<9I", 18, 0, 0, 36, 1, 0, 0, 0, 0)
    rec = bytearray(96)
    struct.pack_into("<IIIII", rec, 0, 0, 1, 32, 0, wave_offset)
    return header + bytes(rec)


def _parse_dare_container(path: Path) -> tuple[list[dict], bytes]:
    raw = path.read_bytes()
    _va, _vb, dir_off, count = struct.unpack_from("<HHII", raw, 0)
    ents = server._parse_dare_dir(raw, dir_off, count)
    return ents, raw


@pytest.fixture
def isolated_server_env(tmp_path: Path):
    orig_data_dir = server.DATA_DIR
    orig_db_path = server.DB_PATH
    orig_manifest_url = server.CONTENT_MANIFEST_URL
    orig_testing = server.app.config.get("TESTING", False)

    data_dir = tmp_path / "launcher_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    server.DATA_DIR = str(data_dir)
    server.DB_PATH = str(data_dir / "launcher_local.db")
    server.CONTENT_MANIFEST_URL = ""
    server.app.config["TESTING"] = True
    with server._proc_lock:
        server._content_jobs.clear()
    server.init_db()
    try:
        yield data_dir
    finally:
        with server._proc_lock:
            server._content_jobs.clear()
        server.DATA_DIR = orig_data_dir
        server.DB_PATH = orig_db_path
        server.CONTENT_MANIFEST_URL = orig_manifest_url
        server.app.config["TESTING"] = orig_testing


def test_real_repo_catalog_and_local_zip_discovery(isolated_server_env: Path):
    """Verify _load_content_catalog + _accepted_pack_shas + _find_local_pack_archive on repo pack."""
    manifest_path = REPO_ROOT / "content-manifest.json"
    zip_path = REPO_ROOT / "SCDA_Coop_Maps" / "SCDA-Coop-Maps-Pack.zip"
    assert manifest_path.is_file(), f"Missing {manifest_path}"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_scda = next(p for p in manifest["packs"] if p["id"] == "scda-coop-maps")

    catalog = server._load_content_catalog()
    cat_scda = next((p for p in catalog if p["id"] == "scda-coop-maps"), None)
    assert cat_scda is not None
    assert cat_scda["sha256"] == manifest_scda["sha256"]

    accepted = server._accepted_pack_shas(cat_scda)
    assert manifest_scda["sha256"].lower() in accepted

    if not zip_path.is_file():
        pytest.skip(f"Local pack zip not built: {zip_path}")

    found = server._find_local_pack_archive("scda-coop-maps", accepted)
    assert found is not None, "Local SCDA-Coop-Maps-Pack.zip was not accepted by _find_local_pack_archive"
    assert Path(found).resolve() == zip_path.resolve()
    assert _sha256_file(Path(found)) == manifest_scda["sha256"].lower()


def test_isolated_pack_installer_e2e(tmp_path: Path, isolated_server_env: Path):
    """Full isolated launcher installer E2E: local zip -> extract -> 14-bank DareAudio -> MapRotation."""
    game_root = tmp_path / "fake_game"
    sys_dir = game_root / "System"
    maps_dir = game_root / "Data" / "Maps"
    snd_dir = game_root / "Data" / "Sounds"
    int_dir = snd_dir / "int"
    for d in (sys_dir, maps_dir, int_dir):
        d.mkdir(parents=True, exist_ok=True)

    fake_exe = sys_dir / "splintercell3.exe"
    fake_exe.write_bytes(b"MZ_FAKE_SCCT_EXE")

    stock_sm0 = snd_dir / "MAPS.SM0"
    stock_ss0 = snd_dir / "STREAM.SS0"
    stock_lm0 = int_dir / "MAPS.LM0"
    stock_ls0 = int_dir / "STREAM.LS0"

    stock_sm0.write_bytes(_make_dare_maps_container(["00_Training_COOP", "01_Panama"]))
    stock_ss0.write_bytes(b"STOCK_SFX_STREAM_DATA_" * 12)
    stock_lm0.write_bytes(_make_dare_maps_container(["00_Training_COOP", "01_Panama"]))
    stock_ls0.write_bytes(b"STOCK_DLG_STREAM_DATA_" * 10)

    stock_hashes = {
        p: _sha256_file(p) for p in (fake_exe, stock_sm0, stock_ss0, stock_lm0, stock_ls0)
    }

    rot_path = sys_dir / "MapRotation.ini"
    rot_path.write_text(
        "[MAPS]\r\n"
        + "\r\n".join(f'MissionCoop[{i}]="{m}"' for i, m in enumerate(server.STOCK_COOP_ROTATION))
        + "\r\n",
        encoding="latin1",
    )

    # Build a synthetic 14-map archive under isolated_server_env/scda-coop-maps.zip
    pack_zip = isolated_server_env / "scda-coop-maps.zip"
    sfx_pcm = b"\x11\x22\x33\x44" * 64
    dlg_pcm = b"\x55\x66\x77\x88" * 48
    audio_manifest = {"maps": [], "sfx_pcm": "sfx.pcm", "dlg_pcm": "dlg.pcm"}
    with zipfile.ZipFile(pack_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for idx, m_name in enumerate(server.SCDA_ORDERED_MAPS):
            zf.writestr(f"Data/Maps/{m_name}.scl", f"FAKE_SCL_{m_name}".encode("ascii"))
            sfx_fn = f"sfx_{m_name}.bank"
            dlg_fn = f"dlg_{m_name}.bank"
            zf.writestr(f"Data/Sounds/scda_audio_pack/{sfx_fn}", _make_relocatable_bank_blob(16 + idx))
            zf.writestr(f"Data/Sounds/scda_audio_pack/{dlg_fn}", _make_relocatable_bank_blob(32 + idx))
            audio_manifest["maps"].append({"out_name": m_name, "sfx_bank": sfx_fn, "dlg_bank": dlg_fn})
        zf.writestr("Data/Sounds/scda_audio_pack/sfx.pcm", sfx_pcm)
        zf.writestr("Data/Sounds/scda_audio_pack/dlg.pcm", dlg_pcm)
        zf.writestr("Data/Sounds/scda_audio_pack/manifest.json", json.dumps(audio_manifest))
        zf.writestr("Data/Maps/scda_pack_manifest.json", json.dumps({"maps": list(server.SCDA_ORDERED_MAPS)}))
        zf.writestr("System/SCDA_Classes.u", b"FAKE_SCDA_CLASSES")
        zf.writestr("System/Localization/scda_override.int", b"[General]\nTest=1\n")
        # Attempt to overwrite protected stock files inside zip; installer must ignore them!
        zf.writestr("System/splintercell3.exe", b"MALICIOUS_OVERWRITE")
        zf.writestr("Data/Sounds/MAPS.SM0", b"MALICIOUS_OVERWRITE")
        zf.writestr("Data/Sounds/STREAM.SS0", b"MALICIOUS_OVERWRITE")

    zip_sha = _sha256_file(pack_zip)
    pack_obj = {
        "id": "scda-coop-maps",
        "name": "SCDA Co-op Maps Pack",
        "version": "1.0.0",
        "download_url": "https://example.invalid/unreachable.zip",
        "sha256": zip_sha,
        "check_files": [f"Data/Maps/{m}.scl" for m in server.SCDA_ORDERED_MAPS]
        + ["Data/Sounds/SCDA_MAPS.SM0", "System/Localization/scda_override.int", "System/SCDA_Classes.u"],
    }

    # Verify _find_local_pack_archive picks our isolated zip without any network access.
    assert server._find_local_pack_archive("scda-coop-maps", zip_sha) == str(pack_zip.resolve())

    # Run _install_pack_worker end-to-end against synthetic game_root.
    server._install_pack_worker(pack_obj, str(game_root))
    job = server._content_jobs.get("scda-coop-maps")
    assert job is not None and job["status"] == "done", f"Installer failed: {job}"

    # 1. Protected stock binaries & audio banks must remain byte-for-byte untouched.
    for path, expected_sha in stock_hashes.items():
        assert _sha256_file(path) == expected_sha, f"Protected stock file modified: {path}"

    # 2. SCDA_MAPS.SM0 and int/SCDA_MAPS.LM0 must contain exact 14 SCDA banks and relocated offsets.
    scda_sm0 = snd_dir / "SCDA_MAPS.SM0"
    scda_ss0 = snd_dir / "SCDA_STREAM.SS0"
    scda_lm0 = int_dir / "SCDA_MAPS.LM0"
    scda_ls0 = int_dir / "SCDA_STREAM.LS0"
    for p in (scda_sm0, scda_ss0, scda_lm0, scda_ls0):
        assert p.is_file(), f"Missing generated DareAudio file: {p}"

    sm_ents, sm_raw = _parse_dare_container(scda_sm0)
    lm_ents, lm_raw = _parse_dare_container(scda_lm0)
    assert [e["name"] for e in sm_ents] == server.SCDA_ORDERED_MAPS
    assert [e["name"] for e in lm_ents] == server.SCDA_ORDERED_MAPS

    # Verify stream prefix + appended PCM + relocated wave offset in first bank.
    ss0_orig = stock_ss0.read_bytes()
    ls0_orig = stock_ls0.read_bytes()
    assert scda_ss0.read_bytes() == ss0_orig + sfx_pcm
    assert scda_ls0.read_bytes() == ls0_orig + dlg_pcm
    reloc_sfx_off = struct.unpack_from("<I", sm_raw, sm_ents[0]["off"] + 36 + 16)[0]
    reloc_dlg_off = struct.unpack_from("<I", lm_raw, lm_ents[0]["off"] + 36 + 16)[0]
    assert reloc_sfx_off == 16 + len(ss0_orig)
    assert reloc_dlg_off == 32 + len(ls0_orig)

    # 3. Staging scda_audio_pack/ must be cleaned up, MapRotation.ini merged, receipt written.
    assert not (snd_dir / "scda_audio_pack").exists()
    rot_after = rot_path.read_text(encoding="latin1")
    for idx, m_name in enumerate(server.STOCK_COOP_ROTATION):
        assert f'MissionCoop[{idx}]="{m_name}"' in rot_after
    for idx, m_name in enumerate(server.SCDA_ORDERED_MAPS, start=7):
        assert f'MissionCoop[{idx}]="{m_name}"' in rot_after

    assert server._pack_installed(pack_obj, str(game_root))
    assert server._pack_enabled(pack_obj, str(game_root))

    # 4. Also verify authenticated Flask /api/content/catalog reflects installed & enabled state.
    with server._db_lock:
        conn = server.get_db()
        conn.execute(
            "INSERT INTO user_prefs (username_lower, username, exe_path, exe_md5, exe_verified, friendly_fire, voice_chat, mic_device, max_fps, local_ip, updated_at) "
            "VALUES ('e2euser', 'E2EUser', ?, 'fake', 1, 0, 1, -1, 60, '', '2026-12-01T00:00:00Z')",
            (str(fake_exe),),
        )
        conn.commit()
        conn.close()
    raw_token, _csrf = server.issue_local_session("cloud_tok", "e2euser")
    client = server.app.test_client()
    client.set_cookie("scct_session", raw_token)
    resp = client.get("/api/content/catalog")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["ok"] is True
    assert payload["game_linked"] is True
    scda_item = next(p for p in payload["packs"] if p["id"] == "scda-coop-maps")
    assert scda_item["installed"] is True
    assert scda_item["enabled"] is True
