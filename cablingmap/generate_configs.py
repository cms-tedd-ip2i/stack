#!/usr/bin/env python3
"""Generate dcs.yaml and per-FC7 Ph2_ACF detector XMLs for one TEDD sector.

This is the stack-side driver for the upstream `cablingmap` sources (UCLouvain
GitLab, phase2tracker/cablingmap). Upstream is mounted read-only and is never
modified: `CablingDisplay.OpticalPP1FromCabling.to_xml()` upstream is an
unimplemented stub (`print("FIXME: to be implemented")`), so the XML writer
lives here instead.

Everything is written to a staging directory. This script NEVER touches
config_files/dcs.yaml or ph2_acf/settings/*.xml -- promoting a staged file is a
separate, explicit operator step (see doc/cablingmap.md).

Usage:
    generate_configs.py --sector-file sector.yaml --outdir staging/
    generate_configs.py --section TEDD_2 --surfaces 34 --topbottom bottom \
                        --sector 1 --outdir staging/
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
import warnings
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

# drawSvg 1.x warns loudly when libcairo is absent. Only PNG raster output
# needs cairo; the YAML/XML paths do not, so the warning is noise here.
warnings.filterwarnings("ignore")

import yaml  # noqa: E402

# Upstream iterates the optical patch panel over this fixed grid; mirrors
# OpticalPP1FromCabling.to_html() in CablingDisplay.py.
_BOX_RANGE = range(0, 37)
_LC_RANGE = range(1, 13)

SECTOR_KEYS = ("section", "layer", "surfaces", "side", "topbottom", "sector")

# Operator-facing names -> upstream (section, layer).
#
# The dashboard talks in double discs, which is how the detector is actually
# described; upstream wants a section plus a layer within it. The dee string
# upstream prints ("TEDD_2+ DD 4 even bottom dee") confirms the mapping.
DOUBLE_DISC = {
    1: ("TEDD_1", 1),
    2: ("TEDD_1", 2),
    3: ("TEDD_2", 1),
    4: ("TEDD_2", 2),
    5: ("TEDD_2", 3),
}

# Operator-facing dee type -> upstream `surfaces`.
DEE_TYPE = {"odd": 12, "even": 34}

# Accepted spellings for `side`, so the dashboard can send words.
SIDE_ALIASES = {"+": "+", "plus": "+", "pos": "+", "positive": "+",
                "-": "-", "minus": "-", "neg": "-", "negative": "-"}


def apply_operator_aliases(spec: dict, double_disc=None, dee_type=None) -> dict:
    """Translate double disc / dee type / side words into upstream keys."""
    if double_disc is not None:
        dd = int(double_disc)
        if dd not in DOUBLE_DISC:
            raise SystemExit(
                f"double disc {dd} is not valid; choose 1-5 "
                f"(1,2 = TEDD_1 layers 1,2; 3,4,5 = TEDD_2 layers 1,2,3)")
        spec["section"], spec["layer"] = DOUBLE_DISC[dd]
    if dee_type is not None:
        key = str(dee_type).strip().lower()
        if key not in DEE_TYPE:
            raise SystemExit(
                f"dee type {dee_type!r} is not valid; choose "
                f"{' or '.join(sorted(DEE_TYPE))}")
        spec["surfaces"] = DEE_TYPE[key]
    if spec.get("side") is not None:
        raw = str(spec["side"]).strip().lower()
        if raw not in SIDE_ALIASES:
            raise SystemExit(
                f"side {spec['side']!r} is not valid; choose + or - "
                f"(plus/minus also accepted)")
        spec["side"] = SIDE_ALIASES[raw]
    if spec.get("topbottom") is not None:
        tb = str(spec["topbottom"]).strip().lower()
        if tb not in ("top", "bottom"):
            raise SystemExit(
                f"topbottom {spec['topbottom']!r} is not valid; "
                f"choose top or bottom")
        spec["topbottom"] = tb
    return spec


# --------------------------------------------------------------------------
# configuration
# --------------------------------------------------------------------------
def load_config(path: Path) -> dict:
    with open(path) as fh:
        cfg = yaml.safe_load(fh)
    for key in ("templates", "module_type_map", "fc7_address"):
        if key not in cfg:
            raise SystemExit(f"{path}: missing required key '{key}'")
    return cfg


def load_sector_file(path: Path) -> dict:
    """Read a papermill-style sector.yaml."""
    with open(path) as fh:
        spec = yaml.safe_load(fh)
    if not isinstance(spec, dict):
        raise SystemExit(f"{path}: expected a mapping")
    missing = [k for k in SECTOR_KEYS if k not in spec]
    if missing:
        raise SystemExit(f"{path}: missing key(s): {', '.join(missing)}")
    return {k: spec[k] for k in SECTOR_KEYS}


# --------------------------------------------------------------------------
# upstream access
# --------------------------------------------------------------------------
def import_upstream(src: Path):
    """Import the upstream modules. They are a flat dir imported by bare name
    and they read sibling data files by relative path, so cwd must be src."""
    src = src.resolve()
    if not (src / "CablingDisplay.py").is_file():
        raise SystemExit(f"--src {src}: CablingDisplay.py not found")
    sys.path.insert(0, str(src))
    os.chdir(src)
    import CablingDisplay  # noqa: E402
    from deeTestCabling import Dee  # noqa: E402
    return CablingDisplay, Dee


def build_dee(Dee, spec: dict):
    return Dee(spec["section"], spec["side"], spec["layer"],
               spec["surfaces"], spec["topbottom"])


# --------------------------------------------------------------------------
# dcs.yaml
# --------------------------------------------------------------------------
DCS_FORMAT_DEFAULTS = {
    "channel_key": "chan",
    "lv_board_offset": 0,
    "hv_board_offset": 12,
    "lv_channels_per_board": 8,
    "hv_channels_per_board": 12,
}


def dcs_channel_map(modules, fmt: dict) -> dict:
    """position -> {hv, lv, module}, the body of dcs.yaml.

    This deliberately does NOT call upstream's ElectricalPP1.to_yaml. That
    method hard-codes both the key name ("channel") and a +1 in the board
    arithmetic, and upstream has since changed the convention: the live
    config_files/dcs_sector5.yaml, and control_ps.py's setgrp handler, both
    use "chan" and boards without the +1. Pinning the format here means the
    output no longer depends on which vintage of the cablingmap source
    happens to be mounted at /opt/cablingmap.

    Everything that varies lives in cablingmap.yaml: dcs_format.
    """
    key = fmt["channel_key"]
    lv_per = fmt["lv_channels_per_board"]
    hv_per = fmt["hv_channels_per_board"]
    out = {}
    for pos, module in enumerate(modules):
        if module is None:
            continue
        out[str(pos)] = {
            "lv": {"board": pos // lv_per + fmt["lv_board_offset"],
                   key: pos % lv_per},
            "hv": {"board": pos // hv_per + fmt["hv_board_offset"],
                   key: pos % hv_per},
            "module": module["assembly_position"],
        }
    return out


def generate_dcs(CablingDisplay, dee, spec, cabling, template, out_path,
                 fmt=None):
    pp = CablingDisplay.ElectricalPP1FromCabling(
        dee, spec["sector"], cablingfilename=cabling, numberPins=True)
    n_mod = sum(1 for m in pp.pp1object.modules if m is not None)
    n_slots = len(pp.pp1object.modules)
    if n_mod == 0:
        raise SystemExit(
            f"refusing to write an empty dcs.yaml: 0 of {n_slots} slots hold a "
            f"module for {dee} sector {spec['sector']}. Valid sectors are 1-6; "
            f"check the sector spec.")

    fmt = {**DCS_FORMAT_DEFAULTS, **(fmt or {})}
    data = {"channels": dcs_channel_map(pp.pp1object.modules, fmt)}

    if template is not None:
        with open(template) as fh:
            template_data = yaml.safe_load(fh)
        if not isinstance(template_data, dict):
            raise TypeError(f"{template}: the global template must be a mapping")
        data.update(template_data)

    with open(out_path, "w") as fh:
        yaml.dump(data, fh)

    return {"path": out_path, "channels": len(data.get("channels", {})),
            "modules": n_mod, "slots": n_slots, "channel_key": fmt["channel_key"]}


# --------------------------------------------------------------------------
# optical links -> per-FC7 XML
# --------------------------------------------------------------------------
def optical_links(CablingDisplay, dee, spec, cabling):
    """Extract (fc7, channel, module, type) for every live optical link.

    Mirrors OpticalPP1FromCabling.to_html(); link labels are "<fc7>.<channel>".
    """
    pp = CablingDisplay.OpticalPP1FromCabling(
        dee, spec["sector"], cablingfilename=cabling, numberPins=True)
    links, empty = [], []
    for box in _BOX_RANGE:
        for lc in _LC_RANGE:
            fib = pp.pp1object.lcFiber((box, lc * 2))
            if not fib:
                continue
            mod = pp.pp1object.module((box, lc * 2))
            fc7_s, ch_s = str(fib).split(".", 1)
            rec = {"fc7": int(fc7_s), "ch": int(ch_s)}
            if mod is None:
                empty.append(rec)
                continue
            rec.update(module=mod["assembly_position"],
                       mfc_type=mod["MFC_type"],
                       ring=mod.get("ring"))
            links.append(rec)
    return links, empty


def _set_target_ip(conn: ET.Element, ip: str) -> None:
    uri = conn.get("uri", "")
    new_uri, n = re.subn(r"target=\d{1,3}(?:\.\d{1,3}){3}", f"target={ip}", uri)
    if n != 1:
        raise SystemExit(
            f"template connection uri has {n} target= addresses, expected 1: {uri!r}")
    conn.set("uri", new_uri)


def _indent_tabs(elem: ET.Element) -> None:
    try:
        ET.indent(elem, space="\t")
    except AttributeError:  # Python < 3.9
        pass


def invert_fmc_assignment(fmc_assignment: dict) -> dict:
    """{'L8': [1,2,3,4], ...} -> {1: 'L8', ...}, rejecting duplicates."""
    out = {}
    for fmc, channels in (fmc_assignment or {}).items():
        for ch in channels:
            ch = int(ch)
            if ch in out:
                raise SystemExit(
                    f"fmc_assignment: channel {ch} listed under both "
                    f"{out[ch]} and {fmc}")
            out[ch] = str(fmc)
    if not out:
        raise SystemExit("fmc_assignment is empty; cannot assign FMCId")
    return out


def build_fc7_xml(template_path: Path, ip: str, links: list[dict],
                  channel_fmc: dict) -> ET.ElementTree:
    """Clone the template and give it exactly one OpticalGroup per installed
    module, with zero-based Id derived from the one-based cabling channel.
    FMCId is looked up using the original one-based channel label.

    Every OpticalGroup in both templates is identical once Id and FMCId are
    ignored (verified), so cloning one prototype and setting those two
    attributes reproduces the template exactly.
    """
    tree = ET.parse(template_path)
    root = tree.getroot()

    beboard = root.find("BeBoard")
    if beboard is None:
        raise SystemExit(f"{template_path}: no <BeBoard>")

    conn = beboard.find("connection")
    if conn is None:
        raise SystemExit(f"{template_path}: no <connection>")
    _set_target_ip(conn, ip)

    protos = beboard.findall("OpticalGroup")
    if not protos:
        raise SystemExit(f"{template_path}: no <OpticalGroup> to use as prototype")
    proto = copy.deepcopy(protos[0])
    for og in protos:
        beboard.remove(og)

    # OpticalGroup is the last child of BeBoard in both templates (connection,
    # configuration, CDCE, OpticalGroup*), so appending preserves order.
    for link in sorted(links, key=lambda r: r["ch"]):
        ch = link["ch"]
        fmc = channel_fmc.get(ch)
        if fmc is None:
            raise SystemExit(
                f"channel {ch} on FC7 {link['fc7']} has no FMC in "
                f"fmc_assignment (known channels: {sorted(channel_fmc)})")
        beboard.append(ET.Comment(
            f" {link['mfc_type']} module {link['module']} "
            f"(ring {link['ring']}) on FC7 {link['fc7']}.{ch} -> FMC {fmc} "))
        og = copy.deepcopy(proto)
        # Cabling labels are 1-based; Ph2_ACF optical-group IDs are 0-based.
        og.set("Id", str(ch - 1))
        og.set("enable", "1")
        og.set("FMCId", fmc)
        beboard.append(og)

    _indent_tabs(root)
    return tree


def write_xml(tree: ET.ElementTree, out_path: Path) -> None:
    """Write with the declaration, CRLF endings and tab indent the existing
    settings XMLs use, so diffs against them stay readable."""
    body = ET.tostring(tree.getroot(), encoding="unicode")
    text = "<?xml version='1.0' encoding='utf-8'?>\n" + body.rstrip() + "\n"
    text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    out_path.write_bytes(text.encode("utf-8"))


def pick_firmware(rules, types, groups):
    """Choose the FC7 firmware image for one board.

    `rules` is the config's `firmware` section, `types` the board's
    {MFC_type: count} and `groups` its module count. Returns
    (image, reason) with exactly one of the two truthy, so a caller always
    has either something to load or a sentence to show the operator.

    Done here, where the cabling map and the config are both in hand, so the
    Global View sector panel can configure a whole sector without asking per
    board. Keyed on the concrete MFC_type rather than the template key,
    because module_type_map merges PS5G and PS10G onto one template while
    their firmwares differ by lpGBT line rate.
    """
    present = sorted(t for t, n in (types or {}).items() if n)
    if not present:
        return None, "no modules on this FC7"
    if len(present) > 1:
        # generate_xmls refuses mixed template groups already, but 2S/PS is
        # not the only way to mix: two PS line rates share a template and
        # would reach here.
        return None, (f"mixed module types ({', '.join(present)}); "
                      f"no single firmware serves them")
    kind = present[0]

    if not rules:
        return None, ("the generator config has no 'firmware' section, so no "
                      "image can be derived; add one")
    for rule in rules.get(kind) or []:
        if groups <= int(rule["max_modules"]):
            return str(rule["image"]), ""
    if not rules.get(kind):
        return None, (f"no firmware rule for module type '{kind}'; "
                      f"add one to the generator config")
    return None, (f"no {kind} firmware for {groups} modules; "
                  f"the configured rules stop at "
                  f"{max(int(r['max_modules']) for r in rules[kind])}")


def generate_xmls(links, cfg, templates_dir: Path, outdir: Path,
                  spec: dict, name_template: str):
    by_fc7 = defaultdict(list)
    for link in links:
        by_fc7[link["fc7"]].append(link)

    type_map = cfg["module_type_map"]
    templates = cfg["templates"]
    addresses = cfg["fc7_address"]
    channel_fmc = invert_fmc_assignment(cfg.get("fmc_assignment"))
    capacity = cfg.get("channels_per_fc7") or {}

    results, problems = [], []
    for fc7 in sorted(by_fc7):
        group = by_fc7[fc7]
        types = Counter(l["mfc_type"] for l in group)

        tkeys = {type_map.get(t) for t in types}
        if None in tkeys:
            unknown = sorted(t for t in types if t not in type_map)
            problems.append(
                f"FC7 {fc7}: module type(s) {unknown} absent from module_type_map")
            continue
        if len(tkeys) > 1:
            problems.append(
                f"FC7 {fc7}: mixes template groups {sorted(tkeys)} "
                f"({dict(types)}); one board cannot use two templates")
            continue
        tkey = tkeys.pop()

        if tkey not in templates:
            problems.append(f"FC7 {fc7}: no template configured for '{tkey}'")
            continue
        tpath = templates_dir / templates[tkey]
        if not tpath.is_file():
            problems.append(f"FC7 {fc7}: template not found: {tpath}")
            continue

        if fc7 not in addresses:
            problems.append(
                f"FC7 {fc7}: no entry in fc7_address; add it to the config "
                f"(known: {sorted(addresses)})")
            continue
        ip = str(addresses[fc7])

        # Range-check channels against what an FC7 offers for this type.
        overflow = [l for l in group
                    if l["mfc_type"] in capacity
                    and l["ch"] > int(capacity[l["mfc_type"]])]
        if overflow:
            problems.append(
                f"FC7 {fc7}: channel(s) "
                f"{sorted(l['ch'] for l in overflow)} exceed the "
                f"{capacity[overflow[0]['mfc_type']]} channels an FC7 offers "
                f"for {overflow[0]['mfc_type']}")
            continue

        tree = build_fc7_xml(tpath, ip, group, channel_fmc)
        fname = name_template.format(
            fc7=fc7, type=sorted(types)[0] if len(types) == 1 else tkey,
            tkey=tkey, section=spec["section"], sector=spec["sector"],
            surfaces=spec["surfaces"], topbottom=spec["topbottom"])
        out_path = outdir / fname
        write_xml(tree, out_path)
        firmware, fw_reason = pick_firmware(
            cfg.get("firmware") or {}, dict(types), len(group))
        results.append({"fc7": fc7, "path": out_path, "ip": ip,
                        "template": tpath.name, "tkey": tkey,
                        "groups": len(group), "types": dict(types),
                        "firmware": firmware, "firmware_reason": fw_reason,
                        "channels": sorted(l["ch"] for l in group)})
    return results, problems


# --------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Generate dcs.yaml and per-FC7 Ph2_ACF XMLs for a TEDD sector.")
    ap.add_argument("--src", default=os.environ.get("CABLINGMAP_SRC", "/opt/cablingmap"),
                    help="upstream cablingmap source dir (read-only)")
    ap.add_argument("--config", default=None,
                    help="cablingmap.yaml (default: alongside this script)")
    ap.add_argument("--templates-dir", default=None,
                    help="dir holding the 2S/PS template XMLs "
                         "(default: from config, else <config dir>/templates)")
    ap.add_argument("--sector-file", default=None,
                    help="papermill-style sector.yaml")
    ap.add_argument("--double-disc", default=None,
                    help="1-5; operator-facing alias setting --section and "
                         "--layer (1,2 = TEDD_1 l1,l2; 3,4,5 = TEDD_2 l1,l2,l3)")
    ap.add_argument("--dee-type", default=None, choices=["odd", "even"],
                    help="operator-facing alias for --surfaces "
                         "(odd = 12, even = 34)")
    for key in SECTOR_KEYS:
        ap.add_argument(f"--{key}", default=None)
    ap.add_argument("--cabling", default=None,
                    help="cabling map json, relative to --src (default from config)")
    ap.add_argument("--outdir", required=True, help="staging output dir")
    ap.add_argument("--skip-dcs", action="store_true")
    ap.add_argument("--skip-xml", action="store_true")
    a = ap.parse_args(argv)

    here = Path(__file__).resolve().parent
    cfg_path = Path(a.config) if a.config else here / "cablingmap.yaml"
    cfg = load_config(cfg_path)

    templates_dir = Path(a.templates_dir) if a.templates_dir else \
        Path(cfg.get("templates_dir") or (here / "templates"))
    if not templates_dir.is_absolute():
        templates_dir = (cfg_path.parent / templates_dir).resolve()

    # sector spec: file first, then CLI overrides, then config defaults
    spec = dict(cfg.get("sector_defaults") or {})
    if a.sector_file:
        spec.update(load_sector_file(Path(a.sector_file)))
    for key in SECTOR_KEYS:
        val = getattr(a, key)
        if val is not None:
            spec[key] = val
    spec = apply_operator_aliases(spec, a.double_disc, a.dee_type)
    missing = [k for k in SECTOR_KEYS if k not in spec or spec[k] is None]
    if missing:
        raise SystemExit(
            f"incomplete sector spec, missing: {', '.join(missing)}. "
            f"Pass --sector-file or the individual flags.")
    for key in ("layer", "surfaces", "sector"):
        spec[key] = int(spec[key])

    if spec["sector"] not in range(1, 7):
        raise SystemExit(
            f"sector {spec['sector']} is out of range; valid sectors are 1-6 "
            f"(the shipped SectorTest.ipynb default of 7 yields an empty config)")

    cabling = a.cabling or cfg.get("cabling_file") or "cablingMap.json"

    outdir = Path(a.outdir).resolve()
    try:
        outdir.mkdir(parents=True, exist_ok=True)
    except PermissionError:
        raise SystemExit(
            f"cannot create {outdir}: permission denied.\n"
            f"Inside the container only /work/staging is a writable mount "
            f"(it is ./config_staging on the host). Use --outdir "
            f"/work/staging or a subdirectory of it.")
    if not os.access(outdir, os.W_OK):
        raise SystemExit(f"{outdir} is not writable")

    CablingDisplay, Dee = import_upstream(Path(a.src))
    if not Path(cabling).is_file():
        raise SystemExit(f"cabling map not found in --src: {cabling}")

    dee = build_dee(Dee, spec)
    print(f"dee    : {dee}")
    print(f"sector : {spec['sector']}")
    print(f"cabling: {cabling}")
    print(f"outdir : {outdir}")
    print()

    summary = {"spec": spec, "dee": str(dee), "outdir": str(outdir)}

    if not a.skip_dcs:
        tmpl = cfg.get("dcs_global_template")
        tmpl_path = None
        if tmpl:
            tmpl_path = Path(tmpl)
            if not tmpl_path.is_absolute():
                tmpl_path = (cfg_path.parent / tmpl_path).resolve()
            if not tmpl_path.is_file():
                raise SystemExit(f"dcs_global_template not found: {tmpl_path}")
        dcs_name = cfg.get("dcs_filename", "dcs.yaml").format(**spec)
        res = generate_dcs(CablingDisplay, dee, spec, cabling, tmpl_path,
                           outdir / dcs_name, fmt=cfg.get("dcs_format"))
        print(f"dcs.yaml : {res['path'].name}  "
              f"{res['channels']} channels ({res['modules']}/{res['slots']} slots)"
              f"  [{res['channel_key']} keys]")
        summary["dcs"] = {"file": res["path"].name, "channels": res["channels"],
                          "modules": res["modules"], "slots": res["slots"],
                          "channel_key": res["channel_key"]}

    if not a.skip_xml:
        links, empty = optical_links(CablingDisplay, dee, spec, cabling)
        if empty:
            print(f"note     : {len(empty)} optical link(s) carry no module and "
                  f"are omitted from the XMLs")
        results, problems = generate_xmls(
            links, cfg, templates_dir, outdir, spec,
            cfg.get("xml_filename", "sector_test_fc7_{fc7}_{type}.xml"))
        print()
        for r in results:
            print(f"FC7 {r['fc7']}  -> {r['path'].name}")
            print(f"           template {r['template']}  target {r['ip']}")
            print(f"           {r['groups']} OpticalGroup(s) {r['types']} "
                  f"channels {r['channels']}")
            print(f"           firmware {r['firmware'] or 'NONE: ' + r['firmware_reason']}")
        summary["xml"] = [
            {"fc7": r["fc7"], "file": r["path"].name, "ip": r["ip"],
             "template": r["template"], "groups": r["groups"],
             "types": r["types"], "firmware": r["firmware"],
             "firmware_reason": r["firmware_reason"],
             "channels": r["channels"]} for r in results]
        summary["omitted_links"] = len(empty)
        if problems:
            print()
            for p in problems:
                print(f"PROBLEM  : {p}", file=sys.stderr)
            summary["problems"] = problems

    (outdir / "generated.json").write_text(json.dumps(summary, indent=2,
                                                      default=str) + "\n")
    print()
    print(f"wrote {outdir}/generated.json")
    print("Nothing in config_files/ or ph2_acf/settings/ has been modified.")
    return 1 if summary.get("problems") else 0


if __name__ == "__main__":
    sys.exit(main())
