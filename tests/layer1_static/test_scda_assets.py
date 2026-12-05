"""Layer 1: Full-pack audit of SCDA models, textures, materials, and interactable visuals."""

import os
import sys
import zipfile

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools", "scda_port"))

import convert_package as cp  # noqa: E402
import reconstruct_packages as rp  # noqa: E402

ZIP_PATH = os.path.join(REPO_ROOT, "SCDA_Coop_Maps", "SCDA-Coop-Maps-Pack.zip")

SCRIPT_PKGS = {
    "core",
    "engine",
    "echelon",
    "echelonai",
    "echeloncharacter",
    "echeloneffect",
    "echelongameobject",
    "echeloningredient",
    "echelonhud",
    "echelonmenus",
    "echelonpattern",
    "editor",
    "unrealgame",
    "fire",
    "scda_classes",
}


def _find_clean_ct_dir():
    for cand in (
        r"D:\Games\Splinter Cell Chaos Theory",
        r"D:\Jeux\Tom Clancys Splinter Cell Chaos Theory",
        REPO_ROOT,
    ):
        if os.path.isfile(os.path.join(cand, "System", "dynamic-pc.umd")):
            return cand
    return None


def _imp_path(pk, imp_idx):
    im = pk.imps[imp_idx]
    nm = pk.name_str(im["nm"])
    if im["out"] < 0:
        return _imp_path(pk, -im["out"] - 1) + "." + nm
    return nm


def _build_export_index():
    ct_dir = _find_clean_ct_dir()
    if ct_dir is None or not os.path.isfile(ZIP_PATH):
        pytest.skip("Clean CT install or SCDA-Coop-Maps-Pack.zip missing")

    retail = cp.RetailIndex(game_dir=ct_dir)
    zf = zipfile.ZipFile(ZIP_PATH, "r")
    zip_pkgs = {
        os.path.splitext(os.path.basename(info.filename))[0].lower(): info.filename
        for info in zf.infolist()
        if os.path.splitext(info.filename)[1].lower() in (".u", ".utx", ".usx", ".ukx", ".scl")
    }

    cache = {}

    def get_exports(stem):
        if stem in cache:
            return cache[stem]
        if stem in zip_pkgs:
            pk = cp.PackageData(raw=zf.read(zip_pkgs[stem]))
        else:
            _, pk = retail._load_retail_pkg(stem)
            if pk is None:
                cache[stem] = None
                return None
        # Aggregate max serialized size per (path, class) AND max across classes per path
        by_path = {}
        for e in pk.exps:
            p = pk.ref_path(e["idx"]).lower()
            prev = by_path.get(p, -1)
            if e["ssz"] > prev:
                by_path[p] = e["ssz"]
            nm = pk.name_str(e["nm"]).lower()
            prev_n = by_path.get(nm, -1)
            if e["ssz"] > prev_n:
                by_path[nm] = e["ssz"]
        cache[stem] = by_path
        return by_path

    return zf, zip_pkgs, get_exports


def test_pack_has_zero_missing_visual_packages_or_objects():
    zf, zip_pkgs, get_exports = _build_export_index()
    try:
        missing_pkgs = []
        missing_objs = []
        for stem, zname in sorted(zip_pkgs.items()):
            pk = cp.PackageData(raw=zf.read(zname))
            for i, im in enumerate(pk.imps):
                cc = pk.name_str(im["cc"])
                if cc == "Package":
                    continue
                is_visual = (
                    cc in ("StaticMesh", "SkeletalMesh", "Texture", "MeshAnimation")
                    or cc.lower().startswith("scx_")
                )
                if not is_visual:
                    continue
                fp = _imp_path(pk, i)
                parts = fp.split(".")
                root = parts[0].lower()
                sub = ".".join(parts[1:]).lower()
                if root in SCRIPT_PKGS:
                    continue
                exps = get_exports(root)
                if exps is None:
                    missing_pkgs.append((zname, cc, fp))
                elif sub and sub not in exps:
                    missing_objs.append((zname, cc, fp))

        assert not missing_pkgs, f"Missing visual packages ({len(missing_pkgs)}): {missing_pkgs[:10]}"
        assert not missing_objs, f"Missing visual objects ({len(missing_objs)}): {missing_objs[:10]}"
    finally:
        zf.close()


def test_pack_nonempty_meshes_materials_and_card_actors_valid():
    zf, zip_pkgs, get_exports = _build_export_index()
    try:
        broken_refs = []
        card_actors_checked = 0
        keycard_actors_checked = 0

        def check_ref(pk, ref, src):
            if ref >= 0 or -ref > len(pk.imps):
                return
            im = pk.imps[-ref - 1]
            cc = pk.name_str(im["cc"])
            if cc == "Package":
                return
            fp = _imp_path(pk, -ref - 1)
            parts = fp.split(".")
            root = parts[0].lower()
            sub = ".".join(parts[1:]).lower()
            if root in SCRIPT_PKGS:
                return
            exps = get_exports(root)
            if exps is None:
                broken_refs.append(("MISSING_PKG", src, cc, fp))
            elif sub not in exps:
                broken_refs.append(("MISSING_OBJ", src, cc, fp))
            elif exps[sub] == 0:
                broken_refs.append(("ZERO_SIZE", src, cc, fp))

        for stem, zname in sorted(zip_pkgs.items()):
            ext = os.path.splitext(zname)[1].lower()
            if ext not in (".utx", ".usx", ".ukx", ".scl"):
                continue
            pk = cp.PackageData(raw=zf.read(zname))
            bn = os.path.basename(zname)

            if ext == ".utx":
                for e in pk.exps:
                    if e["ssz"] == 0 or not pk.exp_cls_name(e).lower().startswith("scx_"):
                        continue
                    try:
                        spans, _, _ = cp.parse_prop_spans(pk.names, e["data"])
                    except Exception:
                        continue
                    for nm, ps, pe in spans:
                        raw = e["data"][ps:pe]
                        _, q = rp.read_ci(raw, 0)
                        info = raw[q]
                        q += 1
                        if (info & 0x0F) == 5:
                            st = (info >> 4) & 7
                            q += {5: 1, 6: 2, 7: 4}.get(st, 0)
                            if info & 0x80:
                                _, q = rp.read_ci(raw, q)
                            ref, _ = rp.read_ci(raw, q)
                            check_ref(pk, ref, f"{bn}:{pk.ref_path(e['idx'])}.{nm}")

            elif ext == ".usx":
                for e in pk.exps:
                    if e["ssz"] == 0 or pk.exp_cls_name(e) != "StaticMesh":
                        continue
                    try:
                        spans, _, _ = cp.parse_prop_spans(pk.names, e["data"])
                    except Exception:
                        continue
                    for nm, ps, pe in spans:
                        if nm.lower() != "materials":
                            continue
                        raw = e["data"][ps:pe]
                        _, q = rp.read_ci(raw, 0)
                        info = raw[q]
                        q += 1
                        st = (info >> 4) & 7
                        q += {5: 1, 6: 2, 7: 4}.get(st, 0)
                        cnt, q = rp.read_ci(raw, q)
                        for _ in range(cnt):
                            try:
                                msp, mpe, _ = cp.parse_prop_spans(pk.names, raw[q:])
                            except Exception:
                                break
                            for mnm, mps, mpend in msp:
                                if mnm.lower() == "material":
                                    mraw = raw[q + mps : q + mpend]
                                    _, mq = rp.read_ci(mraw, 0)
                                    minfo = mraw[mq]
                                    mq += 1
                                    if (minfo & 0x0F) == 5:
                                        mst = (minfo >> 4) & 7
                                        mq += {5: 1, 6: 2, 7: 4}.get(mst, 0)
                                        ref, _ = rp.read_ci(mraw, mq)
                                        check_ref(pk, ref, f"{bn}:{pk.ref_path(e['idx'])}")
                            q += mpe

            elif ext == ".ukx":
                for e in pk.exps:
                    if e["ssz"] == 0 or pk.exp_cls_name(e) != "SkeletalMesh":
                        continue
                    d = e["data"]
                    try:
                        _, p, _ = cp.parse_prop_spans(pk.names, d)
                        p += 25 + 16
                        mcnt, p = rp.read_ci(d, p)
                        if 0 < mcnt < 64:
                            for _ in range(mcnt):
                                mref, p = rp.read_ci(d, p)
                                check_ref(pk, mref, f"{bn}:{pk.ref_path(e['idx'])}")
                    except Exception:
                        continue

            elif ext == ".scl":
                for e in pk.exps:
                    if e["ssz"] == 0:
                        continue
                    cn = pk.exp_cls_name(e)
                    if cn in ("Level", "Model", "Polys", "StaticMesh", "Texture", "Package", "Light", "Brush", "ModelComponent"):
                        continue
                    d = e["data"]
                    try:
                        sf = cp._get_actor_prop_offset(d)
                        spans, _, _ = cp.parse_prop_spans(pk.names, d[sf:])
                    except Exception:
                        continue
                    has_static_mesh = False
                    for nm, ps, pe in spans:
                        nl = nm.lower()
                        if nl not in ("staticmesh", "mesh", "texture", "skins"):
                            continue
                        raw = d[sf + ps : sf + pe]
                        _, q = rp.read_ci(raw, 0)
                        info = raw[q]
                        q += 1
                        pt = info & 0x0F
                        st = (info >> 4) & 7
                        if pt == 5:
                            q += {5: 1, 6: 2, 7: 4}.get(st, 0)
                            if info & 0x80:
                                _, q = rp.read_ci(raw, q)
                            ref, _ = rp.read_ci(raw, q)
                            if nl == "staticmesh" and ref != 0:
                                has_static_mesh = True
                            check_ref(pk, ref, f"{bn}:{cn}.{pk.name_str(e['nm'])}.{nm}")
                        elif pt == 9 and nl == "skins":
                            q += {5: 1, 6: 2, 7: 4}.get(st, 0)
                            cnt, q = rp.read_ci(raw, q)
                            for _ in range(cnt):
                                ref, q = rp.read_ci(raw, q)
                                check_ref(pk, ref, f"{bn}:{cn}.{pk.name_str(e['nm'])}.Skins")
                    if cn == "ECardReader":
                        card_actors_checked += 1
                        assert has_static_mesh, f"{bn}:{pk.name_str(e['nm'])} missing StaticMesh"
                    elif cn == "EKeyCard":
                        keycard_actors_checked += 1
                        assert has_static_mesh, f"{bn}:{pk.name_str(e['nm'])} missing StaticMesh"

        assert card_actors_checked >= 20, f"Too few ECardReader actors checked: {card_actors_checked}"
        assert keycard_actors_checked >= 10, f"Too few EKeyCard actors checked: {keycard_actors_checked}"
        assert not broken_refs, f"Broken asset references ({len(broken_refs)}): {broken_refs[:15]}"
    finally:
        zf.close()


def test_scda_classes_has_zero_missing_asset_imports():
    ct_dir = _find_clean_ct_dir()
    if ct_dir is None or not os.path.isfile(ZIP_PATH):
        pytest.skip("Clean CT install or SCDA-Coop-Maps-Pack.zip missing")

    retail = cp.RetailIndex(game_dir=ct_dir)
    with zipfile.ZipFile(ZIP_PATH, "r") as zf:
        scda_arc = next((n for n in zf.namelist() if n.lower() == "system/scda_classes.u"), None)
        assert scda_arc is not None, "System/SCDA_Classes.u missing from pack zip"
        pk = cp.PackageData(raw=zf.read(scda_arc))

    missing = []
    for i, im in enumerate(pk.imps):
        cc = pk.name_str(im["cc"])
        if cc == "Package":
            continue
        fp = _imp_path(pk, i)
        parts = fp.split(".")
        root = parts[0].lower()
        sub = ".".join(parts[1:]).lower()
        if root in SCRIPT_PKGS:
            continue
        lbl, exps = retail.get_exports(root)
        if lbl is None:
            missing.append(("MISSING_PKG", cc, fp))
        elif sub not in exps:
            missing.append(("MISSING_OBJ", cc, fp))

    assert not missing, f"SCDA_Classes.u has non-retail asset imports: {missing}"
