#!/usr/bin/env python3
"""Compare an address sweep (example/diagnostics/sweep-*.yaml) with the catalog
and the Vitosoft export.

    python scripts/sweep_report.py report run.log --data <export> [-o report.md]
    python scripts/sweep_report.py pages --data <export> --ident 20CB

`report` reads the log of a sweep program: the protocol and the identification
from its header, and every `Raw:` result line. The unit's datapoint type comes
from the identification (`--device` overrides it), and with it the generated
catalog in example/catalogs/de. Each address the unit serves is matched
against the catalog, then against every datapoint of the export that reads
there: one Vitosoft links to the unit's own type (the generator left it out),
one of another revision with the same identification, one of other devices
only. The rest is unknown to Vitosoft. Markdown, to `-o` or stdout.

What "serves" means differs by protocol:

- P300 refuses an address it lacks with error 01, and one inside a datapoint
  as well, so an answered address is where a datapoint starts.
- KW and GWG have no refusal: an address the unit lacks answers 0xFF, and so
  does a byte that holds 0xFF. A byte other than 0xFF is served; KW also
  answers inside a datapoint, so its bytes are matched against the blocks.
- GWG has one address byte per access mode; the sweep's `sweep v1 mode` lines
  give the mode of the results after them.

`pages` prints the pages the export has datapoints on for one identification
(or `--device`), as the `sweep_pages` var of sweep-p300.yaml / sweep-kw.yaml.

Needs the Vitosoft export (`--data`, as scripts/export_catalogs.sh).
"""

from __future__ import annotations

import argparse
import collections
import csv
from dataclasses import dataclass, field
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_HERE)
sys.path.insert(0, _HERE)

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_IDENT = re.compile(r"0x([0-9A-F]{4})(?: \([^)]*\))? HW=0x([0-9A-F]{2})(?: SW=0x([0-9A-F]{2}))?(?:.*?F0=0x([0-9A-F]{4}))?")
_PROTOCOL = re.compile(r"\b(?:report|sweep) v1 .*?\bprotocol=(\w+)")
_MODE = re.compile(r"\bsweep v1 mode (\w+)")
_DONE = re.compile(r"\bsweep v1 done reads=(\d+) s=(\d+)")
# "Raw: 0x7700: 01  u=1 i=1", "Raw: 0x7702: read FAILED (device error, code 01)";
# a GWG line names its mode: "Raw: xram read, 45 ms: 0x0005: 3C  u=60 i=60",
# "Raw: 0x0007: eeprom read FAILED (timeout)".
_RAW = re.compile(r"\bRaw: (?:([^:]*?), \d+ ms: )?0x([0-9A-F]{4}): (.*)$")
_FAILED = re.compile(r"FAILED \(([^)]*)\)")

# GWG access modes by Vitosoft FCRead (gwg_protocol.md, Access modes).
GWG_MODES = {
    "physical_read": "physical",
    "virtual_read": "virtual",
    "eeprom_read": "eeprom",
    "xram_read": "xram",
    "port_read": "port",
    "be_read": "be",
    "kmbus_eeprom_read": "kmbus_eeprom",
}
GWG_MODE_NAMES = set(GWG_MODES.values()) | {"kmbus_ram"}
# The hub's identification bytes: read at boot, no entity.
IDENT_ADDRESSES = range(0xF8, 0xFC)
CONVERSIONS = {"noconversion": 1, "div10": 0.1, "div2": 0.5, "div100": 0.01, "mult10": 10, "mult2": 2, "mult5": 5}


@dataclass
class Sweep:
    protocol: str = ""
    ident: tuple | None = None  # (id, hw, sw, f0)
    device_text: str = ""
    # (mode, address) -> bytes read there; mode is "" off GWG. A block read
    # under KW gives one entry per byte.
    bytes_at: dict = field(default_factory=dict)
    refused: set = field(default_factory=set)
    failed: dict = field(default_factory=dict)
    modes: list = field(default_factory=list)
    done: tuple | None = None  # (reads, seconds)


def parse_log(lines) -> Sweep:
    """The sweep's results from a log, as `esphome logs` printed it."""
    sweep = Sweep()
    mode = ""
    for raw in lines:
        line = _ANSI.sub("", raw.rstrip("\n"))
        if not sweep.protocol:
            m = _PROTOCOL.search(line)
            if m:
                sweep.protocol = m.group(1).upper()
        if sweep.ident is None:
            m = _IDENT.search(line)
            if m:
                sweep.ident = tuple(int(g, 16) if g else None for g in m.groups())
                sweep.device_text = m.group(0)
        m = _MODE.search(line)
        if m:
            mode = m.group(1)
            if mode not in sweep.modes:
                sweep.modes.append(mode)
            continue
        m = _DONE.search(line)
        if m:
            sweep.done = (int(m.group(1)), int(m.group(2)))
            continue
        m = _RAW.search(line)
        if not m:
            continue
        address, rest = int(m.group(2), 16), m.group(3).strip()
        f = _FAILED.search(rest)
        # The line's own mode; a log from firmware that names none takes the
        # last `sweep v1 mode` line's.
        named = _line_mode(m.group(1) or rest) if sweep.protocol == "GWG" else None
        key_mode = named or mode
        if named and named not in sweep.modes:
            sweep.modes.append(named)
        if f:
            if "code 01" in f.group(1):
                sweep.refused.add((key_mode, address))
            else:
                sweep.failed[(key_mode, address)] = f.group(1)
            continue
        values = []
        for token in rest.split():
            if not re.fullmatch(r"[0-9A-F]{2}", token):
                break
            values.append(int(token, 16))
        for i, value in enumerate(values):
            sweep.bytes_at[(key_mode, address + i)] = value
    return sweep


def _line_mode(label: str) -> str | None:
    """The GWG access mode a result line's label starts with, if any."""
    first = label.split(" ", 1)[0] if label else ""
    return first if first in GWG_MODE_NAMES else None


def served(sweep: Sweep, key) -> bool:
    """Whether the unit serves the address: P300 answered; KW and GWG not 0xFF."""
    if key not in sweep.bytes_at:
        return False
    return sweep.protocol == "P300" or sweep.bytes_at[key] != 0xFF


def absent(sweep: Sweep, key) -> bool:
    """Whether the unit lacks the address: P300 refused; KW and GWG read 0xFF."""
    if sweep.protocol == "P300":
        return key in sweep.refused
    return sweep.bytes_at.get(key) == 0xFF


def read_mode(protocol: str, fc_read: str) -> str | None:
    """The sweep mode a Vitosoft datapoint is read in, or None when the sweep cannot read it."""
    fc = (fc_read or "").strip().lower()
    if protocol == "GWG":
        return GWG_MODES.get(fc)
    return "" if fc == "virtual_read" else None


# --- the catalog --------------------------------------------------------------------


def catalog_file(token: str) -> str | None:
    path = os.path.join(_REPO, "example", "catalogs", "de", "index.csv")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["token"] == token:
                return os.path.join(_REPO, "example", "catalogs", "de", row["file"])
    return None


def catalog_entities(path: str, protocol: str) -> list[dict]:
    """The entities of a generated catalog: name, address, length, mode."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    out = []
    for block in text.split("  - platform: vitohome")[1:]:
        name = re.search(r'\n    name: "([^"]*)"', block)
        addr = re.search(r"\n    address: 0x([0-9A-F]+)", block)
        access = re.search(r"\n    access: (\w+)", block)
        if not name or not addr:
            continue
        kind = access.group(1) if access else ""
        if kind in ("gfa", "rpc"):
            continue
        mode = (kind or "physical") if protocol == "GWG" else ""
        length = re.search(r"\n    length: (\d+)", block)
        out.append(
            {
                "name": name.group(1),
                "address": int(addr.group(1), 16),
                "length": int(length.group(1)) if length else 1,
                "mode": mode,
            }
        )
    return out


# --- the report -----------------------------------------------------------------------


def catalog_profile(path: str) -> str:
    """The gen_catalog profile a catalog's header names (`# profile: standard`)."""
    with open(path, encoding="utf-8") as f:
        for line in f:
            m = re.match(r"# profile: (\w+)", line)
            if m:
                return m.group(1)
            if line.strip() and not line.startswith("#"):
                break
    return "standard"


def generator_left_out(cat, token: str, profile: str) -> dict:
    """Event id -> why the generator, at `profile` and its default options,
    emits no entity for it (generate()'s stats["left_out"])."""
    from vitocatalog.renderer import generate

    stats: dict = {}
    generate(cat, token, profile, None, None, stats=stats)
    return stats.get("left_out", {})


def report(sweep: Sweep, cat, token: str | None, catalog_path: str | None) -> str:
    protocol = sweep.protocol
    ident = sweep.ident[0] if sweep.ident else None
    if ident is None and token:
        ident = next((r.get("ident") for r in cat._ident if r["token"] == token), None)
    family = {r["token"] for r in cat._ident if ident is not None and r.get("ident") == ident}
    dp_tokens = {dp: t for t, dp in cat.devices.items()}
    devices_of = collections.defaultdict(set)
    for dp, eids in cat._links.items():
        for eid in eids:
            devices_of[eid].add(dp_tokens.get(dp, dp))
    own_events = {ev.id: ev for ev in cat.events_for(token)} if token else {}

    xml_base = collections.defaultdict(list)
    xml_inside = collections.defaultdict(list)
    for eid, ev in cat._events.items():
        mode = read_mode(protocol, ev.fc_read) if ev.address is not None else None
        if mode is None or (protocol == "GWG" and ev.address > 0xFF):
            continue
        devs = set(devices_of.get(eid, set())) | ({token} if eid in own_events else set())
        entry = {"tech": ev.tech or eid, "name": ev.name, "len": ev.block_length or ev.byte_length or 1, "devs": devs}
        xml_base[(mode, ev.address)].append(entry)
        for i in range(1, min(entry["len"], 64)):
            xml_inside[(mode, ev.address + i)].append(entry)

    entities = catalog_entities(catalog_path, protocol) if catalog_path else []
    cat_base = collections.defaultdict(list)
    cat_inside = collections.defaultdict(list)
    for e in entities:
        cat_base[(e["mode"], e["address"])].append(e["name"])
        for i in range(1, e["length"]):
            cat_inside[(e["mode"], e["address"] + i)].append(e["name"])

    def scope(entries):
        devs = set().union(*(e["devs"] for e in entries))
        if token and token in devs:
            return "own", devs
        if devs & family:
            return "family", devs
        return "other", devs

    def is_ident(key):
        mode, a = key
        if protocol == "GWG":
            return mode == "virtual" and a in IDENT_ADDRESSES
        return 0x00F8 <= a <= 0x00FB

    rows = collections.defaultdict(list)
    for key in sorted(k for k in sweep.bytes_at if served(sweep, k)):
        if key in cat_base:
            rows["catalog"].append(key)
        elif key in cat_inside:
            rows["catalog_inside"].append(key)
        elif is_ident(key):
            rows["ident"].append(key)
        elif key in xml_base:
            rows["xml_" + scope(xml_base[key])[0]].append(key)
        elif key in xml_inside:
            rows["xml_inside"].append(key)
        else:
            rows["unknown"].append(key)
    swept = set(sweep.bytes_at) | sweep.refused | set(sweep.failed)
    cat_keys = sorted(cat_base)
    cat_absent = [k for k in cat_keys if absent(sweep, k)]
    cat_unswept = [k for k in cat_keys if k not in swept]

    def addr(key):
        mode, a = key
        return f"{mode} `0x{a:02X}`" if protocol == "GWG" else f"`0x{a:04X}`"

    def value(key):
        return f"{sweep.bytes_at[key]:02X}"

    def names(entries, limit=3):
        seen = []
        for e in entries:
            label = f"{e['name']} [{e['tech']}, {e['len']} B]" if e["name"] != e["tech"] else f"{e['tech']} [{e['len']} B]"
            if label not in seen:
                seen.append(label)
        return "; ".join(seen[:limit]) + (f" (+{len(seen) - limit})" if len(seen) > limit else "")

    def device_text(devs, limit=4):
        fam = sorted(d for d in devs if d in family)
        other = sorted(d for d in devs if d not in family)
        parts = fam[:limit] + other[: max(0, limit - len(fam))]
        more = len(devs) - len(parts)
        return ", ".join(parts) + (f" +{more}" if more > 0 else "")

    out = []
    w = out.append
    w(f"# Address sweep over {protocol or 'an unknown protocol'}\n")
    w(
        f"Unit: {sweep.device_text or 'no identification in the log'}; datapoint type: "
        f"{token or 'not resolved'}; catalog: `{os.path.relpath(catalog_path, _REPO).replace(os.sep, '/') if catalog_path else 'none'}`."
    )
    if sweep.done:
        w(f"The sweep finished: {sweep.done[0]} reads in {sweep.done[1]} s.")
    else:
        w("The log has no `sweep v1 done` line: the capture ended before the sweep.")
    if protocol == "GWG":
        w(f"Modes: {', '.join(sweep.modes) or 'none logged'}.")
    w("")
    w("| Outcome | Addresses |\n|---|---|")
    served_n = sum(1 for k in sweep.bytes_at if served(sweep, k))
    w(f"| served | {served_n} |")
    if protocol == "P300":
        w(f"| refused (error 01) | {len(sweep.refused)} |")
    else:
        w(f"| read 0xFF (not served, or 0xFF) | {len(sweep.bytes_at) - served_n} |")
    w(f"| failed otherwise | {len(sweep.failed)} |\n")
    w("| Served address | Count |\n|---|---|")
    for key, label in (
        ("catalog", "an entity's address in the catalog"),
        ("catalog_inside", "a byte inside a block a catalog entity reads"),
        ("ident", "the identification, read by the hub"),
        ("xml_own", "not in the catalog; Vitosoft links a datapoint there to this type"),
        ("xml_family", "not in the catalog; a datapoint of another revision with this identification"),
        ("xml_other", "not in the catalog; a datapoint of other devices only"),
        ("xml_inside", "not in the catalog; inside a Vitosoft datapoint's block"),
        ("unknown", "unknown to Vitosoft"),
    ):
        w(f"| {label} | {len(rows[key])} |")

    w(f"\n## Catalog entities the unit does not serve ({len(cat_absent)})\n")
    if protocol != "P300":
        w("Every byte read 0xFF, which can also be a value.\n")
    for k in cat_absent:
        w(f"- {addr(k)} {'; '.join(cat_base[k][:3])}")
    if cat_unswept:
        w(
            f"\n{len(cat_unswept)} catalog addresses were not swept, e.g. "
            + ", ".join(addr(k) for k in cat_unswept[:12])
            + "."
        )

    w("\n## Catalog values outside their options or range\n")
    w(
        "One-byte datapoints of the type, read once: a value outside what the catalog decodes "
        "is a wrong definition, a unit that differs, or a module the unit lacks (0xFF).\n"
    )
    odd = 0
    fills = []
    for ev in own_events.values():
        mode = read_mode(protocol, ev.fc_read) if ev.address is not None else None
        key = (mode, ev.address)
        if mode is None or key not in sweep.bytes_at or (ev.block_length or 1) != 1 or (ev.bit_length or 0) not in (0, 8):
            continue
        raw = sweep.bytes_at[key]
        opts = [v.enum_address_value for v in (ev.values or []) if v.enum_address_value is not None]
        problem = None
        if ev.enum_type and opts:
            if raw not in opts:
                problem = f"read {raw}, options {opts[:10]}"
        else:
            factor = CONVERSIONS.get((ev.conversion or "").lower())
            try:
                low, up = float(ev.lower), float(ev.upper)
            except (TypeError, ValueError):
                low = up = None
            if factor is not None and low is not None and low < up:
                signed = raw - 256 if low < 0 and raw >= 128 else raw
                val = signed * factor
                if not low <= val <= up:
                    problem = f"read {val:g}, range {ev.lower}..{ev.upper}"
        if problem and raw == 0xFF:
            fills.append(key)
        elif problem:
            odd += 1
            w(f"- {addr(key)} {ev.tech}: {problem}")
    if fills:
        fills.sort()
        w(
            f"- read 0xFF, outside what they decode ({len(fills)}; a module the unit lacks?): "
            + ", ".join(addr(k) for k in fills)
        )
    if not odd and not fills:
        w("None.")

    def table(key, title, note=""):
        w(f"\n## {title} ({len(rows[key])})\n")
        if note:
            w(note + "\n")
        if not rows[key]:
            return
        w("| Address | Read | Vitosoft datapoint(s) | Devices |\n|---|---|---|---|")
        for k in rows[key][:400]:
            entries = xml_base[k]
            w(f"| {addr(k)} | `{value(k)}` | {names(entries)} | {device_text(scope(entries)[1])} |")
        if len(rows[key]) > 400:
            w(f"\n{len(rows[key]) - 400} more not shown.")

    own_at = collections.defaultdict(list)
    for ev in own_events.values():
        mode = read_mode(protocol, ev.fc_read) if ev.address is not None else None
        if mode is not None:
            own_at[(mode, ev.address)].append(ev)
    w(f"\n## Served, linked to this type in Vitosoft, not in the catalog ({len(rows['xml_own'])})\n")
    if rows["xml_own"]:
        profile = catalog_profile(catalog_path) if catalog_path else "standard"
        try:
            left_out = generator_left_out(cat, token, profile)
        except SystemExit as exc:
            left_out = {}
            w(f"The generator does not run for {token}: {exc}\n")
        w(
            f"Why the generator left each one out, run as for the catalog: profile {profile} "
            "(from its header) and the default options.\n"
        )
        w("| Address | Read | Vitosoft datapoint | Why left out |\n|---|---|---|---|")
    for k in rows["xml_own"][:400]:
        for ev in own_at[k]:
            label = f"{ev.name} [{ev.tech}]" if ev.name and ev.name != ev.tech else ev.tech
            why = left_out.get(ev.id, "the generator emits it; the catalog was made with other options or data")
            w(f"| {addr(k)} | `{value(k)}` | {label} | {why} |")
    table("xml_family", "Served, a datapoint of another revision with this identification only")
    table("xml_other", "Served, a datapoint of other devices only")
    w(f"\n## Served, inside a Vitosoft datapoint's block ({len(rows['xml_inside'])})\n")
    for k in rows["xml_inside"][:400]:
        w(f"- {addr(k)} `{value(k)}` in {names(xml_inside[k], 2)}")
    w(f"\n## Served, unknown to Vitosoft ({len(rows['unknown'])})\n")
    by_page = collections.defaultdict(list)
    for k in rows["unknown"]:
        by_page[(k[0], k[1] >> 8)].append(k)
    for (mode, page), keys in sorted(by_page.items()):
        label = f"{mode} " if mode else ""
        w(f"- {label}page `{page:02X}` ({len(keys)}): " + ", ".join(f"`{k[1]:04X}`={value(k)}" for k in keys))
    if sweep.failed:
        w(f"\n## Other failures ({len(sweep.failed)})\n")
        for reason, n in collections.Counter(sweep.failed.values()).most_common():
            w(f"- {reason}: {n}")
    return "\n".join(out) + "\n"


def family_pages(cat, ident: int | None, token: str | None) -> list[int]:
    tokens = {token} if token else {r["token"] for r in cat._ident if r.get("ident") == ident}
    pages = set()
    for t in tokens:
        for ev in cat.events_for(t):
            if ev.address is not None and read_mode("P300", ev.fc_read) is not None:
                pages.add(ev.address >> 8)
    return sorted(pages)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    rep = sub.add_parser("report", help="compare a sweep log with the catalog and the export")
    rep.add_argument("log")
    rep.add_argument("--data", required=True, help="the Vitosoft export directory")
    rep.add_argument("--device", help="datapoint type token; default: resolved from the identification")
    rep.add_argument("--catalog", help="generated catalog; default: example/catalogs/de/<type>.yaml")
    rep.add_argument("--protocol", choices=("P300", "KW", "GWG"), help="default: from the log's header")
    rep.add_argument("-o", "--output", help="Markdown file; default: stdout")
    pag = sub.add_parser("pages", help="the pages the export has datapoints on, for sweep_pages")
    pag.add_argument("--data", required=True)
    group = pag.add_mutually_exclusive_group(required=True)
    group.add_argument("--ident", help="identification, hex (e.g. 20CB): all its revisions")
    group.add_argument("--device", help="one datapoint type token")
    args = parser.parse_args(argv)

    from vitocatalog.loader import load_catalog

    cat = load_catalog(args.data)
    if args.command == "pages":
        pages = family_pages(cat, int(args.ident, 16) if args.ident else None, args.device)
        print(", ".join(f"0x{p:02X}" for p in pages))
        print(f"# {len(pages)} pages, {len(pages) * 256} addresses", file=sys.stderr)
        return 0

    with open(args.log, encoding="utf-8", errors="replace") as f:
        sweep = parse_log(f)
    if args.protocol:
        sweep.protocol = args.protocol
    if not sweep.protocol:
        sweep.protocol = "P300" if sweep.refused else "KW"
        print(f"warning: no protocol in the log; assuming {sweep.protocol} (--protocol)", file=sys.stderr)
    token = args.device
    if not token and sweep.ident and sweep.ident[2] is not None:
        device_id, hw, sw, f0 = sweep.ident
        token, why = cat.resolve(device_id, hw, sw, f0)
        if not token:
            print(f"warning: identification not resolved ({why}); give --device", file=sys.stderr)
    catalog_path = args.catalog or (catalog_file(token) if token else None)
    text = report(sweep, cat, token, catalog_path)
    if args.output:
        with open(args.output, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
