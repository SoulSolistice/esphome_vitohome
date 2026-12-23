"""Setup data: Vitosoft's display rules for the entities of one catalog, and the
probe reads that evaluate them (docs/setup_identification.md, section 5).

Vitosoft hides a menu or a datapoint while a rule on other datapoints holds:
coding 00 at 0x7700 says which heating circuits exist, 0x7754 whether solar
is fitted. The setup firmware reads those datapoints once (the probe list of
its device id) and logs their raw bytes in the finder link; the catalog
editor evaluates the rules on them and hides what the unit's setup excludes.

Per catalog, ``<stem>.setup.json`` (``sidecar``):

    probes    key -> the read: address (hex), length, access ("" own space)
    facts     tech id -> the datapoint a rule tests: its probe, the field in
              the probe's bytes (offset, width, shift, mask), its name, its
              options and borders in the catalog's language
    rules     id -> {"all": true (AND) | false (OR), "tests": [[fact, op, value]]}
              with op "==" or "!=", the value raw; a rule that holds hides
    hides     [{"rows": [{"own": [rule ids], "menus": [[rule ids], ...]}, ...],
              "ids": [entity ids]}]: a row is hidden when one of its own rules
              holds, or when every menu it sits in is hidden by a rule of that
              menu or one above it. Vitosoft can list one field in several
              rows, such as one per burner-control chip: the entity is hidden
              when all of them are. Entities that hide alike share an entry

Per device id, the union of its catalogs' probes is its probe list
(``probe_lists``), published in ``probes.json`` under an id that changes with
the list, so the link of an older firmware stays readable.

A probe key is ``[access:]AAAA/L``: the hex address and the read length,
under GWG with the access mode. The hub takes the same strings.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import json

from .constants import GFA_CHIP_ADDRESS, PROTO_GWG
from .models import Event
from .transforms import _access_for, _bit_field, _enum_options, _is_reachable

SCHEMA = 2
# The longest read a probe makes: a coding block read whole is at most this.
PROBE_MAX_LENGTH = 8
# P80, the chip byte the GFA menus test, is the chip the hub reads at 0x7650
# for the identification: the finder link's gfa=.
GFA_FACT = "gfa"
_OPS = {0: "==", 1: "!="}


def probe_key(access: str, address: int, length: int) -> str:
    return f"{access + ':' if access else ''}{address:04X}/{length}"


def _fact(ev: Event, protocol: str) -> dict | None:
    """How to read the datapoint a rule tests, or None when no probe can."""
    access = _access_for(ev, protocol)
    if access == "gfa" and ev.address == GFA_CHIP_ADDRESS:
        return {"probe": GFA_FACT}
    if ev.address is None or access in ("gfa", "rpc") or not _is_reachable(ev, protocol):
        return None
    block = ev.block_length or ev.byte_length or 1
    bits = _bit_field(ev)
    if bits is not None:
        offset, shift, mask = bits
        width = 1
    elif ev.bit_length:
        return None
    else:
        offset, shift, mask = ev.byte_position or 0, 0, None
        width = ev.byte_length or block
    if width > 4:
        return None
    # The block whole where it is short, as the catalog reads it (P300 refuses
    # a read inside a block); else its start, when the field is there.
    if block <= PROBE_MAX_LENGTH:
        length = block
    elif offset == 0:
        length = width
    else:
        return None
    if offset + width > length:
        return None
    out = {"probe": probe_key(access, ev.address, length), "offset": offset, "width": width}
    if mask is not None:
        out["shift"], out["mask"] = shift, mask
    return out


def sidecar(catalog, device: str, protocol: str, entities: dict[str, list[Event]]) -> dict | None:
    """The setup data for one catalog: *entities* maps its entity ids to
    Vitosoft's rows of what they read. None when no rule touches an entity."""
    groups = catalog._rules.get("groups", {})
    conditions = catalog._rules.get("conditions", {})
    nested = {g["parent"] for g in groups.values() if g["parent"]}
    by_event: dict[str, list[str]] = {}
    by_group: dict[str, list[str]] = {}
    for rid, g in groups.items():
        if rid in nested or g["parent"]:
            continue  # a nested group composes others; not evaluated
        if g["event"]:
            by_event.setdefault(g["event"], []).append(rid)
        if g["group"]:
            by_group.setdefault(g["group"], []).append(rid)

    facts: dict[str, dict] = {}
    rules: dict[str, dict] = {}

    def usable(rid: str) -> bool:
        if rid in rules:
            return True
        tests = []
        for c in conditions.get(rid, ()):
            ev = catalog._events.get(c["event"])
            val = catalog._values.get(c["value"])
            if ev is None or val is None or val.enum_address_value is None or c["op"] not in _OPS:
                return False
            fact = facts.get(ev.tech) or _fact(ev, protocol)
            if fact is None:
                return False
            if ev.tech not in facts:
                fact["name"] = ev.name
                options = _enum_options(ev)
                if options:
                    fact["options"] = {str(v): label for v, label in options}
                if ev.lower or ev.upper:
                    fact["borders"] = [ev.lower, ev.upper]
                facts[ev.tech] = fact
            tests.append([ev.tech, _OPS[c["op"]], val.enum_address_value])
        if not tests:
            return False
        rules[rid] = {"all": groups[rid]["kind"] == 1, "tests": tests}
        return True

    dp_id = catalog.devices.get(device)

    def row_rules(ev: Event) -> tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]:
        """The rules that hide one row: its own, and those per menu."""
        own = sorted({r for r in by_event.get(ev.id, ()) if usable(r)})
        chains = []
        eid = getattr(ev, "group_of", "") or ev.id
        for gid, _order in catalog._glinks.get(eid, ()):
            if catalog._groups.get(gid, {}).get("dp") != dp_id:
                continue
            chain: list[str] = []
            seen: set[str] = set()
            while gid and gid not in seen:
                seen.add(gid)
                chain += [r for r in by_group.get(gid, ()) if usable(r)]
                gid = catalog._groups.get(gid, {}).get("parent", "")
                gid = "" if gid == "-1" else gid
            chains.append(tuple(sorted(set(chain))))
        # A menu without a rule keeps the row shown whatever the others say.
        return tuple(own), tuple(dict.fromkeys(chains)) if chains and all(chains) else ()

    # Entities that hide alike share one entry: a menu's rules repeat for every
    # datapoint in it.
    hides: dict[tuple, list[str]] = {}
    for oid, events in entities.items():
        # Vitosoft shows a row only in a menu.
        rows = tuple(dict.fromkeys(row_rules(ev) for ev in [e for e in events if catalog.in_menu(e, device)] or events[:1]))
        # A row without a rule keeps the entity shown.
        if all(own or menus for own, menus in rows):
            hides.setdefault(rows, []).append(oid)
    if not hides:
        return None
    used = {r for rows in hides for own, menus in rows for r in (*own, *(r for c in menus for r in c))}
    rules = {r: rules[r] for r in sorted(used)}
    used_facts = {t[0] for r in rules.values() for t in r["tests"]}
    facts = {k: facts[k] for k in sorted(used_facts)}
    probes = {}
    for f in facts.values():
        key = f["probe"]
        if key != GFA_FACT and key not in probes:
            access, _, rest = key.rpartition(":")
            address, length = rest.split("/")
            probes[key] = {"address": address, "length": int(length), "access": access}
    hide_list = [
        {"rows": [{"own": list(own), "menus": [list(c) for c in menus]} for own, menus in rows], "ids": ids}
        for rows, ids in hides.items()
    ]
    return {"schema": SCHEMA, "probes": dict(sorted(probes.items())), "facts": facts, "rules": rules, "hides": hide_list}


def list_id(prefix: str, keys: list[str]) -> str:
    return f"{prefix}-{hashlib.sha1('|'.join(keys).encode()).hexdigest()[:6]}"


def probe_lists(per_device: dict[str, set[str]], protocol_of: dict[str, str], default_size: int = 12) -> dict:
    """``probes.json``: one list per device id (4 hex digits) from the probe
    keys of its catalogs, and a default list of the keys most device ids share
    (P300/KW), for an id the setup firmware was not given a list for."""
    lists: dict[str, dict] = {}
    current: dict[str, str] = {}
    shared: Counter = Counter()
    for device, keys in sorted(per_device.items()):
        reads = sorted(keys, key=lambda k: (k.rpartition(":")[0], int(k.rpartition(":")[2].split("/")[0], 16)))
        if not reads:
            continue
        lid = list_id(device, reads)
        lists[lid] = {"device": device, "reads": reads}
        current[device] = lid
        if protocol_of.get(device) != PROTO_GWG:
            shared.update(reads)
    default = sorted((k for k, _n in shared.most_common(default_size)), key=lambda k: int(k.split("/")[0], 16))
    if default:
        lid = list_id("any", default)
        lists[lid] = {"device": None, "reads": default}
        current["any"] = lid
    return {"schema": SCHEMA, "lists": lists, "current": current}


def dump_probe_lists(probes: dict) -> str:
    """Diff-friendly JSON: one list per line."""
    rows = ",\n".join(f"    {json.dumps(k)}: {json.dumps(v, separators=(',', ':'))}" for k, v in probes["lists"].items())
    current = json.dumps(probes["current"], separators=(",", ":"), sort_keys=True)
    return f'{{\n  "schema": {probes["schema"]},\n  "current": {current},\n  "lists": {{\n{rows}\n  }}\n}}\n'
