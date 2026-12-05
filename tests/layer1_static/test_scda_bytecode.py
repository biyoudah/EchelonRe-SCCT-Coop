"""Layer 1: Static UnrealScript bytecode, native-flag, and cross-package closure checks."""

import json
import os
import re
import struct
import sys

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools", "scda_port"))

import convert_package as cp  # noqa: E402

SCDA_CLASSES_PATH = os.path.join(REPO_ROOT, "SCDA_Coop_Maps", "pack_staging", "System", "SCDA_Classes.u")
CONV_ROOT = os.path.join(REPO_ROOT, "SCDA_Coop_Maps", "converted")
META_PATH = os.path.join(REPO_ROOT, "tools", "scda_port", "map_metadata.json")
HOOKS_CPP = os.path.join(REPO_ROOT, "coop-net", "src", "scda_hooks.cpp")


def test_scda_classes_native_flags_and_bytecode_refs():
    if not os.path.isfile(SCDA_CLASSES_PATH):
        pytest.skip("SCDA_Classes.u not staged")
    pk = cp.PackageData(SCDA_CLASSES_PATH)

    # 1. Zero RF_Native on exports, zero FUNC_Native / iNative on UFunctions
    for e in pk.exps:
        assert (e["fl"] & 0x04000000) == 0, f"Export {pk.name_str(e['nm'])} still has RF_Native"
        if pk.exp_cls_name(e) == "Function":
            inative, _oper, fflags = struct.unpack("<HBI", e["data"][-7:])
            assert inative == 0 and (fflags & 0x400) == 0, (
                f"Function {pk.ref_path(e['out'])}.{pk.name_str(e['nm'])} has FUNC_Native/iNative={inative}"
            )

    # 2. Check EX_StringConst / DynamicLoadObject <Pkg>.<Obj> refs against RetailIndex + scda_hooks.cpp prefixes
    hooks_txt_low = open(HOOKS_CPP, "r", encoding="utf-8").read().lower()
    retail = cp.RetailIndex()
    pat = re.compile(rb"([A-Za-z0-9_]+)\.([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)?)")

    for e in pk.exps:
        if pk.exp_cls_name(e) not in ("Function", "State"):
            continue
        for m in pat.finditer(e["data"]):
            pkg_name = m.group(1).decode("ascii")
            obj_name = m.group(2).decode("ascii")
            full = f"{pkg_name}.{obj_name}"
            if retail.has_retail_pkg(pkg_name.lower()) is not None:
                _, exps = retail.get_exports(pkg_name.lower())
                if obj_name.lower() in exps or obj_name.split(".")[-1].lower() in exps:
                    continue
            # Must be explicitly handled in scda_hooks.cpp (_wcsnicmp is case-insensitive)
            handled_prefix = f"{pkg_name.lower()}." in hooks_txt_low or full.lower() in hooks_txt_low
            assert handled_prefix, (
                f"SCDA_Classes.u {pk.ref_path(e['out'])}.{pk.name_str(e['nm'])} references '{full}' "
                "which is not in retail CT and not handled in scda_hooks.cpp"
            )


def test_all_14_maps_esearchlight_mesh_and_pattern_class():
    if not os.path.isdir(CONV_ROOT):
        pytest.skip("Converted maps directory missing")
    with open(META_PATH, "r", encoding="utf-8") as f:
        maps = json.load(f)["maps"]

    for _m, info in maps.items():
        out_name = info["out_name"]
        scl_path = os.path.join(CONV_ROOT, out_name, "Data", "Maps", f"{out_name}.scl")
        if not os.path.isfile(scl_path):
            pytest.skip(f"Missing {scl_path}")
        pk = cp.PackageData(scl_path)
        for e in pk.exps:
            if pk.exp_cls_name(e).lower() == "esearchlight":
                sf_end = cp._get_actor_prop_offset(e["data"])
                spans, _, _ = cp.parse_prop_spans(pk.names, e["data"][sf_end:])
                prop_names = {nm.lower() for nm, _, _ in spans}
                assert "mesh" in prop_names, f"{out_name}: ESearchLight {pk.name_str(e['nm'])} missing Mesh fallback"


def test_all_14_maps_echelonlevelinfo_patterns_and_patrols_intact():
    if not os.path.isdir(CONV_ROOT):
        pytest.skip("Converted maps directory missing")
    import reconstruct_packages as rp

    with open(META_PATH, "r", encoding="utf-8") as f:
        maps = json.load(f)["maps"]

    leaked_bark_props = {
        "repetitionbs", "casualsb", "banks", "highstresssb",
        "highstressbs", "normalsb", "normalbs", "bank",
    }
    for _m, info in maps.items():
        out_name = info["out_name"]
        scl_path = os.path.join(CONV_ROOT, out_name, "Data", "Maps", f"{out_name}.scl")
        if not os.path.isfile(scl_path):
            pytest.skip(f"Missing {scl_path}")
        pk = cp.PackageData(scl_path)
        level_info = next((e for e in pk.exps if pk.exp_cls_name(e).lower() == "echelonlevelinfo"), None)
        assert level_info is not None, f"{out_name}: missing EchelonLevelInfo"
        d = level_info["data"]
        sf_end = cp._get_actor_prop_offset(d)
        spans, pe, _ = cp.parse_prop_spans(pk.names, d[sf_end:])
        assert sf_end + pe == len(d), f"{out_name}: EchelonLevelInfo parsed {sf_end + pe}/{len(d)}"

        prop_names = set()
        for nm, ps, _ in spans:
            prop_names.add(nm.lower())
            _, q = rp.read_ci(d[sf_end + ps :], 0)
            pt = d[sf_end + ps + q] & 0x0F
            assert pt != 0, f"{out_name}: EchelonLevelInfo has type=0 property {nm}"
        leaked = prop_names & leaked_bark_props
        assert not leaked, f"{out_name}: EchelonLevelInfo leaked BarkEvents sub-props {sorted(leaked)}"
        assert "patterns" in prop_names, f"{out_name}: EchelonLevelInfo missing Patterns"
        assert "patrols" in prop_names, f"{out_name}: EchelonLevelInfo missing Patrols"
