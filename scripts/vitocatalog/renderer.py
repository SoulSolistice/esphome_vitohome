"""Name deduplication, YAML anchor sharing, and full package generation."""

from __future__ import annotations

from collections import defaultdict
import dataclasses
from difflib import SequenceMatcher
import re
import textwrap

from .composite import composites, gwg_composites
from .constants import (
    _SCHALTZEITEN_RECORD_LEN,
    _WEEKDAYS,
    ACCESS_PLATFORMS,
    ACTION_WARNING,
    CONFIRMED_PREFIX,
    DESTRUCTIVE_ACTION_NOTE,
    FIRMWARE_NAMES,
    GFA_PLATFORMS,
    LABELLED_PREFIX,
    NO_BORDERS_CAUTION,
    PROTO_GWG,
    PROTO_P300,
    RPC_PLATFORMS,
    TAG_PREFIX,
)
from .emitter import _mode_select_caveat, build_entity_spec, render_entity_lines
from .loader import Catalog
from .models import CommentSpec, EntitySpec, Event
from .qualifiers import tell_apart
from .special import (
    _device_id_lines,
    _error_history_entries,
    _error_history_lines,
    _error_history_slot,
    _hydro_schedule_entries,
    _hydro_schedule_lines,
    _hydro_schedule_shape,
    _is_error_history,
    _is_identification,
    _is_schaltzeiten,
    _resolve_fault_codes,
    _resolve_gfa_codes,
    _schaltzeiten_entries,
    _schaltzeiten_lines,
)
from .transforms import (
    _access_for,
    _bit_field_bytes,
    _conversion_scale,
    _default_icon,
    _german_name,
    _gfa_decode_key,
    _is_destructive_action,
    _is_diagnostic,
    _is_lon_bound_rpc,
    _is_lon_input,
    _is_mode_select,
    _is_reachable,
    _is_rpc_action,
    _is_sensor_status,
    _is_writable,
    _profile_drop_reason,
    _protocol_for_device,
    _read_only_blocks,
    _rpc_action_parameter,
    _rpc_array_records,
    _rpc_prefix,
    _unit_for,
)


def _bit_width(ev: Event) -> int:
    """The field's width in bits when it is narrower than its bytes, else 0."""
    width = ev.bit_length or 0
    return width if 0 < width < 8 * (ev.byte_length or ev.block_length or 1) else 0


# A coding datapoint's name starts with its coding address: "(A0) ...",
# "(32⁄33) ...".
_CODING_PREFIX = re.compile(r"^\(([0-9A-F]{2,3}(?:⁄[0-9A-F]{2,3})?)\) ")


def _bes_spelling(code: str) -> str | None:
    """The BES writes a coding address whose first digit is A-F with that digit
    in decimal: (A0) is (100), (C5) is (125). None for any other address."""
    if len(code) == 2 and code[0] in "ABCDEF" and code[1] in "0123456789ABCDEF":
        return f"{int(code[0], 16)}{code[1]}"
    return None


def _bem_spelling(code: str) -> str | None:
    """The BEM's spelling of a BES coding address from 100 up: (102) is (A2).
    None for any other address."""
    if len(code) == 3 and code.isdigit() and 100 <= int(code) <= 159:
        return f"{'ABCDEF'[int(code) // 10 - 10]}{code[2]}"
    return None


def _coding_numbers(events: list[Event], key, bes: bool = False, panel: bool = False) -> dict[int, list[str]]:
    """Per event (by id()), both spellings of its coding address when another
    event of the same field carries the other one ((A0) and (100) at EEPROM
    0x1D on the GWG Vitodens), on a BES unit (*bes*) for every address it
    spells in decimal, and on a GWG panel unit (*panel*) for a BES address
    from 100 up, hex first: (A2⁄102). Different codings on one field are not
    merged."""
    groups: dict[tuple, set[str]] = {}
    for ev in events:
        if ev.address is not None and (m := _CODING_PREFIX.match(ev.name or "")):
            groups.setdefault(key(ev), set()).add(m.group(1))
    out: dict[int, list[str]] = {}
    for ev in events:
        if ev.address is None or not (m := _CODING_PREFIX.match(ev.name or "")):
            continue
        own = m.group(1)
        codes = groups[key(ev)]
        other = _bes_spelling(own)
        pair = [own, other] if other and (bes or other in codes) else None
        if pair is None:
            hexed = next((c for c in codes if _bes_spelling(c) == own), None)
            pair = [own, hexed] if hexed else None
        if pair is None and panel and (bem := _bem_spelling(own)):
            pair = [bem, own]
        if pair:
            out[id(ev)] = pair
    return out


def _coding(name: str) -> str:
    m = _CODING_PREFIX.match(name or "")
    return m.group(1) if m else ""


def _range(ev: Event) -> tuple[float, float] | None:
    """The borders, None without a usable pair."""
    try:
        lo, hi = float(ev.lower), float(ev.upper)
    except ValueError:
        return None
    return (lo, hi) if lo < hi else None


def _common_range(ev: Event, variants: list[Event]) -> Event:
    """*ev* with the range every variant of it allows. Two definitions of one
    quantity can have different borders (0..127 and 20..127 for the maximum
    system flow temperature at 0x5737); a write stays inside both."""
    own = _range(ev)
    ranges = {v.tech: r for v in variants if v.conversion == ev.conversion and (r := _range(v)) and r != own}
    if own is None or not ranges:
        return ev
    lo, hi = max(own[0], *(r[0] for r in ranges.values())), min(own[1], *(r[1] for r in ranges.values()))
    if (lo, hi) == own or lo >= hi:
        return ev
    also = ", ".join(f"{r[0]:g}..{r[1]:g} ({tech})" for tech, r in ranges.items())
    note = f"Vitosoft has {own[0]:g}..{own[1]:g} here and {also} for the same field: the range both allow"
    return dataclasses.replace(ev, lower=f"{lo:g}", upper=f"{hi:g}", row_note=note)


def _lists_states(ev: Event) -> bool:
    """Whether the definition is a list of states rather than a quantity."""
    return not _unit_for(ev) and sum(v.enum_address_value is not None for v in ev.values or []) >= 2


def _differs(a: Event, b: Event) -> bool:
    """Whether two definitions of one field mean different things: another
    coding address with another text, a list of states against a quantity with
    a unit, one coding address with another text and range, another width,
    another unit or another scale. Rows that differ only in name, borders or a
    stale factor are variants of one datapoint (_common_range), and so is one
    coding under two numberings: the BES spelling, or "(00) Anzahl Kessel" and
    "(35) Anzahl Kessel" at 0x5735 on V300CM1x."""
    na, nb = _german_name(a), _german_name(b)
    ca, cb = _coding(na), _coding(nb)
    ta, tb = (re.sub(r"[\W_]", "", n[len(c) + 2 if c else 0 :].lower()) for n, c in ((na, ca), (nb, cb)))
    other_text = SequenceMatcher(None, ta, tb).ratio() < 0.7
    if other_text and ca and cb and ca != cb and _bes_spelling(ca) != cb and _bes_spelling(cb) != ca:
        return True
    # "(40) Kennung Anschlusserweiterung EA1" and "(40) Laufzeit Stellantrieb"
    # in seconds at 0x7740: under one coding the texts need not be far apart.
    states_and_quantity = (_lists_states(a) and _unit_for(b)) or (_lists_states(b) and _unit_for(a))
    if states_and_quantity and (other_text or (ca and cb)):
        return True
    # "(05) Differenztemperatur Kessel" 0..40 and "(05) Brennerkennlinie" 0..99.
    ra, rb = _range(a), _range(b)
    if other_text and ca and cb and ra and rb and ra != rb:
        return True
    if (a.byte_length or a.block_length) != (b.byte_length or b.block_length):
        return True
    ua, ub = _unit_for(a), _unit_for(b)
    if ua and ub and ua != ub:
        return True
    sa, sb = _conversion_scale(a), _conversion_scale(b)
    return sa is not None and sb is not None and sa != sb


def _is_raw_companion(ev: Event) -> bool:
    """Vitosoft's raw twin of a converted datapoint (GWG_Timer13MinRohwert)."""
    return "Rohwert" in (ev.tech or "") or "Rohwert" in (ev.name or "")


def _make_obj_id(tech: str, used: set[str]) -> str:
    """A unique, valid ESPHome id from a technical identifier. Preserves the
    technical name (it is the join key back to Viessmann); sanitises only what
    ESPHome forbids and de-duplicates with a numeric suffix."""
    base = re.sub(r"[^0-9A-Za-z_]", "_", tech or "")
    base = re.sub(r"_+", "_", base).strip("_")
    if not base or base[0].isdigit():
        base = ("id_" + base) if base else "id_dp"
    cand = base
    i = 2
    while cand in used:
        cand = f"{base}_{i}"
        i += 1
    used.add(cand)
    return cand


def _esphome_object_id(name: str) -> str:
    """The id ESPHome derives from an entity name -- and compares for
    uniqueness -- per esphome.helpers: lower-case, spaces to "_", anything
    outside [a-z0-9_-] to "_". So "Pegel" and "pegel", or two names differing
    only in an umlaut, collide."""
    return re.sub(r"[^a-z0-9_-]", "_", (name or "").lower().replace(" ", "_"))


_NAME_LINE = re.compile(r'^(\s*name: )"(.*)"$')
_ID_LINE = re.compile(r"^\s*id: (\S+)$")
_ADDRESS_LINE = re.compile(r"^\s*address: (\S+)")
_BYTE_LINE = re.compile(r"^\s*byte_offset: (\d+)")


def _clean_name(name: str) -> str:
    """A Vitosoft UI label made fit for an ESPHome entity name: surrounding and
    repeated whitespace removed (several labels end in a space), and "/"
    replaced by U+2044 FRACTION SLASH -- the look-alike ESPHome itself
    substitutes, since "/" is reserved as a URL path separator."""
    return re.sub(r"\s+", " ", (name or "").strip()).replace("/", "⁄")


def _name_slug(name: str) -> str:
    """The name as ESPHome compares it, with the YAML escapes undone."""
    return _esphome_object_id(name.replace('\\"', '"').replace("\\\\", "\\"))


def _make_names_unique(buckets: dict, lang: str, added_ids: frozenset | set = frozenset()) -> int:
    """Clean every name (_clean_name), then give the entities whose name repeats
    within their platform a qualifier, "Level (RF subscriber 1)".

    Vitosoft UI names are not unique (one "Pegel" per RF participant, "nicht
    belegt" for every unused slot), and ESPHome refuses a duplicate name per
    platform. qualifiers.py has the words. A name the firmware around the
    catalog has on that platform (FIRMWARE_NAMES) is taken as well.
    An entity in *added_ids* (a hardware finding gave it to the device) takes
    the qualifier alone, so adding it does not rename the one the device
    already has.
    Returns the number of renamed entities. Mutates the bucket chunks."""
    renamed = 0
    for platform, chunks in buckets.items():
        firmware = {_esphome_object_id(name) for name in FIRMWARE_NAMES.get(platform, ())}
        groups: dict[str, tuple[list, list]] = {}
        taken = set(firmware)
        for _key, _label, lines in chunks:
            name_idx = next((i for i, ln in enumerate(lines) if _NAME_LINE.match(ln)), None)
            if name_idx is None:
                continue
            m = _NAME_LINE.match(lines[name_idx])
            name = _clean_name(m.group(2))
            lines[name_idx] = f'{m.group(1)}"{name}"'
            oid, address, byte = (
                next((m.group(1) for ln in lines if (m := pattern.match(ln))), "")
                for pattern in (_ID_LINE, _ADDRESS_LINE, _BYTE_LINE)
            )
            slug = _name_slug(name)
            taken.add(slug)
            groups.setdefault(slug, ([], []))[oid in added_ids].append((lines, name_idx, (oid, address, int(byte or 0))))
        for slug, (own, added) in groups.items():
            for members, others in ((own, slug in firmware), (added, slug in firmware or bool(own))):
                if len(members) < 2 and not others:
                    continue
                said = tell_apart([member for _lines, _idx, member in members], lang, plain=not others)
                for (lines, name_idx, (oid, _address, _byte)), text in zip(members, said, strict=True):
                    if not text:
                        continue
                    m = _NAME_LINE.match(lines[name_idx])
                    name = f"{m.group(2)} ({text})"
                    if _name_slug(name) in taken:
                        name = f"{m.group(2)} ({oid})"
                    taken.add(_name_slug(name))
                    lines[name_idx] = f'{m.group(1)}"{name}"'
                    renamed += 1
    return renamed


def _inject_diagnostic(lines: list[str]) -> list[str]:
    """Add entity_category: diagnostic once, if not already present."""
    if any(ln.strip().startswith("entity_category:") for ln in lines):
        return lines
    for idx, ln in enumerate(lines):
        if ln.startswith("  name:"):
            lines.insert(idx + 1, "  entity_category: diagnostic")
            return lines
    return lines


def _share_codes_blocks(chunk: list[str], anchors: dict) -> list[str]:
    """Write a ``codes:`` map that already appeared in this catalog as a YAML
    alias of its first occurrence.

    A catalog repeats one map on many slots -- the system fault-history slots
    carry the device's codes each, and with --gfa-chip the GFA slots share the
    chip's map. Done on the chunks in OUTPUT order, after sorting: the first
    occurrence gets ``&<id>_codes`` and every later identical block becomes
    ``*<id>_codes``, so an alias can never precede its anchor (a YAML error).
    Flash is not affected: the component emits identical tables once
    (emit_option_table). ``anchors`` is kept by the caller per catalog."""
    head = next((i for i, ln in enumerate(chunk) if ln.strip() == "codes:"), None)
    if head is None:
        return chunk
    indent = chunk[head][: len(chunk[head]) - len("codes:")]
    end = head + 1
    while end < len(chunk) and chunk[end].startswith(indent + "  0x"):
        end += 1
    body = tuple(chunk[head + 1 : end])
    if body in anchors:
        return [*chunk[:head], f"{indent}codes: *{anchors[body]}  # same map as above", *chunk[end:]]
    oid = next((ln.split("id:", 1)[1].strip() for ln in chunk if ln.strip().startswith("id:")), "map")
    anchors[body] = f"{oid}_codes"
    return [*chunk[:head], f"{indent}codes: &{anchors[body]}", *chunk[head + 1 :]]


def generate(
    catalog: Catalog,
    device: str,
    profile: str,
    include_re: str | None,
    exclude_re: str | None,
    emit_device_id: bool = True,
    emit_error_history: bool = True,
    error_codes: bool = True,
    error_code_set: str = "auto",
    reachable_only: bool = True,
    order: str = "address",
    protocol: str | None = None,
    stats: dict | None = None,
    partial_writes: bool = True,
    gfa_chip: str | None = None,
) -> str:
    """Render the package for one device token.

    ``order`` is "address" (entities sorted by Optolink address) or "group"
    (entities sorted by the Vitosoft navigation tree -- ecnEventTypeGroup --
    with a section comment per functional group). ``stats``, if a dict is
    passed, receives {"entities", "real_entities", "comments", "gfa_ids"} so
    callers (export_all) can tell a real catalog from an empty shell without
    parsing the output, and "left_out": event id -> why no entity reads it
    (scripts/sweep_report.py)."""
    # Which Optolink protocol this catalog targets. It changes what is
    # reachable, whether anything is writable, and whether `access:` is
    # emitted -- see _is_reachable / _is_writable / FCREAD_TO_GWG_ACCESS.
    protocol = _protocol_for_device(device, protocol)

    events = catalog.events_for(device)
    if not events:
        raise SystemExit(
            f"device {device!r} not found or has no events. Run with --list-devices to see available device tokens."
        )

    lang = getattr(catalog, "culture", "de")  # the generator's own names (_UI_TEXT)
    codes_map, codes_note = _resolve_fault_codes(catalog, device, error_codes, error_code_set)
    gfa_map, gfa_note = _resolve_gfa_codes(catalog, gfa_chip) if error_codes else (None, "")

    inc = re.compile(include_re) if include_re else None
    exc = re.compile(exclude_re) if exclude_re else None

    # Error-history events, emitted in a second pass. A unit whose every real
    # datapoint needs KBUS/GFA/RPC access (Dekamatik cascades, M-Bus meters,
    # ...) -- or whose only reachable rows become comments (a bare status enum
    # with no options, a >4-byte blob) -- is not an Optolink device, and the
    # generic 0x7507 system fault history would poll an address that can never
    # answer. That is decided after the main pass, on the true count of emitted
    # entities: the status enum at 0x7561 passes every cheap "reachable
    # datapoint" check yet emits nothing. FehlerHis* per-slot archives carry
    # their own FCRead and are gated only on that, since they are genuine
    # per-unit datapoints.
    deferred_history: list[Event] = []

    # Per-entity chunks: (sort_key, group_label, lines). Emitted per platform in
    # key order; in "group" order a section comment is inserted whenever the
    # group label changes. In "address" order the keys are the processing
    # sequence (events are pre-sorted by address).
    buckets: dict[str, list[tuple[tuple, str, list[str]]]] = {
        "sensor": [],
        "binary_sensor": [],
        "number": [],
        "select": [],
        "switch": [],
        "text": [],
        "text_sensor": [],
        "button": [],
    }
    comments: list[str] = []
    seq = 0
    tagged = 0  # entities with a `# vito:` metadata line (Catalog.tags_for)
    confirmed = 0  # entities carrying a hardware finding (CONFIRMED_PREFIX)
    added_ids: set[str] = set()  # ids of entities only a finding gives the device
    entity_events: dict[str, Event] = {}  # entity id -> the event it reads

    def _add_chunk(platform: str, ev: Event | None, lines: list[str]):
        """Append one entity's lines with its sort key and group label, under
        its metadata tags (Catalog.tags_for) when Vitosoft gives it any and
        its hardware findings (confirmed.py)."""
        nonlocal seq, tagged, confirmed
        seq += 1
        if ev is not None and any(ln.startswith("- ") for ln in lines):
            tags = catalog.tags_for(ev, device)
            if tags:
                lines = [TAG_PREFIX + " ".join(tags), *lines]
                tagged += 1
            if getattr(ev, "labelled", ""):
                lines = [LABELLED_PREFIX + ev.labelled, *lines]
            if getattr(ev, "confirmed", ()):
                lines = [*(CONFIRMED_PREFIX + c for c in ev.confirmed), *lines]
                confirmed += 1
            if getattr(ev, "added", False):
                added_ids.update(m.group(1) for ln in lines if (m := _ID_LINE.match(ln)))
            for ln in lines:
                if m := _ID_LINE.match(ln):
                    entity_events[m.group(1)] = ev
        if order == "group" and ev is not None:
            gsort, glabel = catalog.group_for(ev, device)
        else:
            gsort, glabel = (), ""  # () sorts first: hub-fed entities lead
        buckets[platform].append(((gsort, seq), glabel, ["  " + ln if ln else "" for ln in lines]))

    # De-duplication identity: the FIELD -- (address, byte_position,
    # bit_position, bit width) -- not the base address alone, since one block
    # carries many distinct fields at different BytePositions
    # (HWIndex_SM1/SWIndex_SM1 at 0x0A68, the RF_TeilnehmerInfo_* families,
    # ...). A bit field is not the byte it sits in: GWG_K17Heizkreisevorhanden
    # is bit 0 of EEPROM 0x05, next to the whole-byte
    # GWG_K11HKPDrehzahlreduziertByte. True duplicates (the same
    # field via several event variants) still fold into one entity. The access
    # mode is part of the identity under GWG: its address space is per mode, so
    # 0x01/port and 0x01/eeprom are different datapoints. It is empty for every
    # other protocol but an RPC reading, whose parameter is part of its identity
    # too: the sixteen LON participant entries share 0xA010 and differ only in it.
    # A GFA read lives in the burner control's own address space, and how it
    # decodes is part of its identity: P09 at 0x4009 is rpm on most chips and %
    # on one (_gfa_decode_key), two entities, each tagged with its chips.
    def _field_key(ev: Event) -> tuple:
        access = _access_for(ev, protocol)
        if access == "rpc":
            detail = tuple(_rpc_prefix(ev) or ())
        elif access == "gfa":
            detail = _gfa_decode_key(ev)
        else:
            detail = ()
        return (ev.address, ev.byte_position or 0, ev.bit_position or 0, _bit_width(ev), access, detail)

    seen_addr: set[tuple] = set()
    seen_base: set[tuple] = set()  # (address, access) of every emitted datapoint
    alternates = 0  # second definitions of a field, read-only (alternate_note)
    used_ids: set[str] = set()
    gfa_ids: list[str] = []  # ids of the GFA burner-control slots (gfa_companion)
    kept = 0
    real_entities = 0  # emitted entities that are NOT the hub-fed device_id
    dropped_unreachable = 0
    dropped_lon_inputs = 0  # nvi* left out by the profile (_is_lon_input)
    rpc_readings = 0  # emitted with `access: rpc` (P300 remote procedure readings)
    gfa_readings = 0  # emitted with `access: gfa` (the burner control, 0x6B)
    gfa_chips_seen: set[str] = set()  # chips named in their `gfa=` tags
    dropped_rpc_readings = 0  # left out by the profile (_profile_drop_reason)
    rpc_actions = 0  # procedures emitted as `type: action` buttons (_is_rpc_action)
    destructive_actions = 0  # of those, emitted commented out (_is_destructive_action)
    dropped_bare_actions = 0  # no parameter where siblings take one (_rpc_selector_addresses)
    hydro_programs = 0  # heat-pump weekly programs fanned out per day (_hydro_schedule_shape)
    seen_actions: set[tuple] = set()
    left_out: dict[str, str] = {}  # event id -> why no entity reads it

    def _leave(ev: Event, reason: str):
        left_out[ev.id] = reason

    def _unreachable(ev: Event) -> str:
        return f"this engine has no read for FCRead {ev.fc_read or 'none'} over {protocol}"

    def _field_taken(ev: Event) -> str:
        defs = emitted.get(_field_key(ev), [])
        if defs:
            return f"the same field as {defs[0].name!r} ({defs[0].tech}), already emitted"
        return "its field is already emitted"

    dropped_wide_addr = 0
    history_suppressed = False
    gwg_system_history_suppressed = False

    # Hub-fed device identity (covers the 0xF8..0xFB identification reads,
    # which are then suppressed below).
    if emit_device_id:
        oid = _make_obj_id("device_type", used_ids)
        _add_chunk("text_sensor", None, _device_id_lines(oid, lang))
        kept += 1

    ro_blocks = _read_only_blocks(events, protocol)
    bit_field_bytes = _bit_field_bytes(events, protocol)
    status_bytes = {(ev.address, ev.byte_position) for ev in events if _is_sensor_status(ev)}

    # Within one address, a "Rohwert" row (Vitosoft's raw companion of a
    # converted datapoint at the same field, e.g. GWG_Timer13MinRohwert next to
    # GWG_Timer13Min) sorts last: the field de-duplication below keeps the first
    # event of a field, and in link order the raw twin can come first. The sort
    # is stable, so every other event keeps its order.
    def _raw_companion_last(ev: Event) -> tuple:
        return (ev.address or 0, _is_raw_companion(ev))

    # VWMS is the BES in the wall-mounting base; VBT2's settings are S1-S7.
    codings = _coding_numbers(
        events,
        _field_key,
        bes=device.startswith(("GWG_VBES", "GWG_VWMS")),
        panel=device.startswith(("GWG_VBES", "GWG_VWMS", "GWG_VBEM")),
    )

    # A field Vitosoft defines more than once with different meanings
    # (_differs): two definition families linked to one device (NRF_* and
    # Ecotronic_* at 0x570A, WPR3_* and WPR_* on the heat pumps), or two
    # codings on one bit. The first definition in the device's menus leads and
    # keeps its writes; the others follow read-only, each naming the lead and
    # what tells them apart (alternate_note).
    by_key: dict[tuple, list[Event]] = defaultdict(list)
    for ev in sorted(events, key=_raw_companion_last):
        if ev.address is not None and not _is_raw_companion(ev):
            by_key[_field_key(ev)].append(ev)
    lead: dict[tuple, Event] = {}
    others: dict[int, list[Event]] = {}
    for key, evs in by_key.items():
        if len(evs) < 2 or not any(_differs(a, b) for n, a in enumerate(evs) for b in evs[n + 1 :]):
            continue
        shown = [e for e in evs if catalog.in_menu(e, device)]
        lead[key] = shown[0] if shown else evs[0]
        others[id(lead[key])] = [e for e in evs if e is not lead[key] and _differs(lead[key], e)]
    emitted: dict[tuple, list[Event]] = {}  # field -> the definitions emitted for it

    def _lead_last(ev: Event) -> tuple:
        key = _field_key(ev) if ev.address is not None else None
        return (*_raw_companion_last(ev), key in lead and lead[key] is not ev)

    def _rows_of(ev: Event) -> list[Event]:
        """Every row Vitosoft has for what an entity reads: its own and those
        folded into it, but for commands that only write there ("reset")."""
        same = by_key.get(_field_key(ev), ()) if ev.address is not None else ()
        own = next((e for e in same if e.id == ev.id), ev)
        others = [e for e in same if e.id != ev.id and (e.access_type != 2 or own.access_type == 2)]
        return [ev, *(e for e in others if not _differs(own, e))]

    def alternate_note(ev: Event, first: Event) -> str:
        why = []
        if catalog.in_menu(first, device) and not catalog.in_menu(ev, device):
            why.append("only that one is in this device's menus")
        why += [f"Vitosoft hides this one when {r}" for r in catalog.hide_rules(ev, device)]
        if not why:
            why.append("nothing in the export says which applies")
        return f"Vitosoft also defines this field as {first.name!r} ({first.tech}); " + "; ".join(why) + ". Read-only"

    for ev in sorted(events, key=_lead_last):
        # Special datapoints are handled independently of profile/name filters.
        if emit_device_id and _is_identification(ev):
            _leave(ev, "the identification: the hub reads it, the device_type entity shows it")
            continue

        if emit_error_history and _is_error_history(ev):
            # The SYSTEM history (ecnsysEventType~Error / the 0x7507 fallback)
            # and the GFA (Feuerungsautomat) FehlerHis* archive are different
            # subsystems and BOTH emit -- the system one owns "Letzter Fehler"
            # and the fault-code map; GFA slots are named, disabled, and carry
            # no Vitotronic map. A FehlerHis* slot is checked on its own FCRead
            # like any datapoint; the generic system archive additionally
            # needs the device to emit at least one real entity (second pass).
            # An archive read by procedure call (the heat-pump fault buffers) is
            # reachable record by record -- one call per index, fanned out in
            # the second pass (_rpc_array_records). Any other RPC history row
            # has no slot shape and stays out, with the filter off too.
            rpc_array = _rpc_array_records(ev, protocol) is not None
            rpc_other = (getattr(ev, "fc_read", "") or "").strip().lower() == "remote_procedure_call" and not rpc_array
            if (reachable_only and not (rpc_array or _is_reachable(ev, protocol))) or rpc_other:
                dropped_unreachable += 1
                _leave(ev, "an error history read by procedure call without record shape" if rpc_other else _unreachable(ev))
                continue
            deferred_history.append(ev)
            continue

        # GWG addresses a single byte. The guard sits above every remaining
        # branch, so the fan-out paths (Schaltzeiten below) are covered too; a
        # wider address would make the hub reject the whole catalog at config
        # time. Error history is deferred above, and the second pass applies the
        # same guard per slot.
        if protocol == PROTO_GWG and ev.address is not None and ev.address > 0xFF:
            dropped_wide_addr += 1
            _leave(ev, f"address 0x{ev.address:04X}: GWG addresses one byte")
            continue

        # Weekday switching-time programs: one 56-byte token -> 7 per-day `text`
        # entities at base + day*8 (only the 8-byte-record shape; see
        # _is_schaltzeiten).
        if _is_schaltzeiten(ev):
            if (reachable_only and not _is_reachable(ev, protocol)) or _access_for(ev, protocol) == "rpc":
                dropped_unreachable += 1
                _leave(ev, _unreachable(ev))
                continue
            # The block's BASE passed the 8-bit guard above, but the fan-out
            # reaches base + 6*8, so a base near 0xFF would still emit
            # out-of-range weekday addresses. Drop the whole block rather than
            # a partial week.
            if protocol == PROTO_GWG and ev.address is not None:
                last = ev.address + (len(_WEEKDAYS) - 1) * _SCHALTZEITEN_RECORD_LEN
                if last > 0xFF:
                    dropped_wide_addr += 1
                    _leave(ev, f"its last day at 0x{last:04X}: GWG addresses one byte")
                    continue
            if ev.address is not None and _field_key(ev) in seen_addr:
                _leave(ev, _field_taken(ev))
                continue
            if ev.address is not None:
                seen_addr.add(_field_key(ev))
                emitted.setdefault(_field_key(ev), []).append(ev)
            sz_access = _access_for(ev, protocol)
            for entry in _schaltzeiten_entries(ev, lang):
                oid = _make_obj_id(entry["seed"], used_ids)
                _add_chunk("text", ev, _schaltzeiten_lines(entry, oid, sz_access))
                kept += 1
                real_entities += 1
            continue

        # A heat pump's weekly program (Vitosoft MappingType HydroCT /
        # HydroPhaseCT*): seven read-only raw day entities, each at its day's
        # first record (_hydro_schedule_shape). Not decoded: the export does
        # not describe the record layout.
        if _hydro_schedule_shape(ev) is not None:
            if (reachable_only and not _is_reachable(ev, protocol)) or _access_for(ev, protocol) == "rpc":
                dropped_unreachable += 1
                _leave(ev, _unreachable(ev))
                continue
            if _field_key(ev) in seen_addr:
                _leave(ev, _field_taken(ev))
                continue
            seen_addr.add(_field_key(ev))
            emitted.setdefault(_field_key(ev), []).append(ev)
            hs_access = _access_for(ev, protocol)
            for entry in _hydro_schedule_entries(ev, lang):
                oid = _make_obj_id(entry["seed"], used_ids)
                _add_chunk("text_sensor", ev, _hydro_schedule_lines(entry, oid, hs_access))
                kept += 1
                real_entities += 1
            hydro_programs += 1
            continue

        # A procedure (P300): one `type: action` button, disabled by default and
        # under a warning, in every profile but minimal (an action is not a
        # value). The parameter is PrefixWrite, else FunctionValue
        # (_rpc_action_parameter). A reset or deletion is emitted commented out.
        if _is_rpc_action(ev, protocol):
            target = ev.name or ""
            if profile == "minimal":
                _leave(ev, "profile minimal: a procedure, not a value")
                continue
            if (inc and not inc.search(target)) or (exc and exc.search(target)):
                _leave(ev, "its name is filtered out by --include / --exclude")
                continue
            prefix, prefix_source = _rpc_action_parameter(ev)
            if not prefix and ev.address in catalog.rpc_selector_addresses():
                # Its siblings pick their function by the parameter; this one
                # names none, so a press would call the address blind.
                dropped_bare_actions += 1
                _leave(ev, "a procedure without the parameter its siblings at this address take")
                continue
            key = (ev.address, tuple(prefix))
            if key in seen_actions:
                _leave(ev, "the same procedure and parameter as an action already emitted")
                continue
            seen_actions.add(key)
            action = EntitySpec(
                platform="button",
                platform_type="action",
                name=ev.name or ev.tech,
                address=ev.address,
                access="rpc",
                access_source=ev.fc_write,
                prefix=prefix,
                prefix_source=prefix_source,
                entity_category="config",
                disabled_by_default=True,
                leading_comments=list(ACTION_WARNING),
            )
            action.id = _make_obj_id(ev.tech or ev.name, used_ids)
            if _is_destructive_action(ev):
                action.leading_comments = []
                body = ["# " + ln if ln else "#" for ln in render_entity_lines(action)]
                _add_chunk("button", ev, [*DESTRUCTIVE_ACTION_NOTE, *body])
                destructive_actions += 1
                _leave(ev, "a destructive procedure: in the catalog, commented out")
                continue
            _add_chunk("button", ev, render_entity_lines(action))
            kept += 1
            rpc_actions += 1
            continue

        dropped_by_profile = _profile_drop_reason(ev, profile)
        if dropped_by_profile:
            if _is_lon_input(ev) and (not reachable_only or _is_reachable(ev, protocol)):
                dropped_lon_inputs += 1
            elif _is_lon_bound_rpc(ev) and protocol == PROTO_P300:
                dropped_rpc_readings += 1
            _leave(ev, dropped_by_profile)
            continue
        target = ev.name or ""
        if (inc and not inc.search(target)) or (exc and exc.search(target)):
            _leave(ev, "its name is filtered out by --include / --exclude")
            continue
        first = None
        if ev.address is not None and _field_key(ev) in seen_addr:
            defs = emitted.get(_field_key(ev), [])
            if not defs or ev.access_type == 2 or not all(_differs(d, ev) for d in defs):
                _leave(ev, _field_taken(ev))
                continue
            # Address 0 is where Vitosoft puts datapoints without an Optolink
            # address (BESS); only GWG reads there.
            if ev.address == 0 and protocol != PROTO_GWG:
                _leave(ev, "address 0: Vitosoft's place for datapoints without an Optolink address")
                continue
            first = defs[0]
        # A raw twin is the same bytes as the datapoints already emitted at its
        # address, even where those are bit fields of it (the BEM clock byte
        # 0xF5 holds hours and tens of minutes).
        if _is_raw_companion(ev) and (ev.address, _access_for(ev, protocol)) in seen_base:
            _leave(ev, "the raw twin of a datapoint already emitted at its address")
            continue

        if reachable_only and not _is_reachable(ev, protocol):
            dropped_unreachable += 1
            _leave(ev, _unreachable(ev))
            continue

        definition = ev
        # Both spellings of the coding address.
        nums = codings.get(id(ev))
        if nums:
            ev = dataclasses.replace(ev, name=f"({'⁄'.join(nums)}) {ev.name[len(_coding(ev.name)) + 3 :]}")
        if first is not None:
            ev = dataclasses.replace(ev, access_type=1, fc_write="")
        elif ev.address is not None and _is_writable(ev, protocol):
            same = [e for e in by_key.get(_field_key(ev), ()) if e is not definition and not _differs(definition, e)]
            ev = _common_range(ev, same)

        spec = build_entity_spec(ev, profile, protocol, partial_writes, ro_blocks, bit_field_bytes)
        if spec is None:
            _leave(ev, "no Optolink address")
            continue
        if isinstance(spec, CommentSpec):
            comments.extend(spec.lines)
            head = spec.lines[0] if spec.lines else ""
            m = re.search(r"@ 0x[0-9A-Fa-f]+: (.*)", head)
            _leave(ev, "a comment in the catalog: " + (m.group(1) if m else head.lstrip("# ")))
            continue
        # The value of a sensor whose status byte the same block carries.
        if spec.platform == "sensor" and spec.byte_offset is not None and spec.bit_mask is None:
            behind = spec.byte_offset + (spec.byte_length or 1)
            if (ev.address, behind) in status_bytes and behind < spec.length:
                spec.status_offset = behind
        # An RPC reading needs a platform that takes `access: rpc`, which only the
        # read-only ones do; anything else could not carry its prefix.
        if _access_for(ev, protocol) == "rpc" and spec.platform not in RPC_PLATFORMS:
            dropped_unreachable += 1
            _leave(ev, f"a procedure reading as {spec.platform}, which takes no `access: rpc`")
            continue
        # Likewise a GFA read: the component takes `access: gfa` on the
        # read-only platforms only, and there is no GFA write.
        if _access_for(ev, protocol) == "gfa" and spec.platform not in GFA_PLATFORMS:
            dropped_unreachable += 1
            _leave(ev, f"a burner-control read as {spec.platform}, which takes no `access: gfa`")
            continue

        if ev.address is not None:
            seen_addr.add(_field_key(ev))
            seen_base.add((ev.address, _access_for(ev, protocol)))
            emitted.setdefault(_field_key(ev), []).append(definition)
        if first is not None:
            spec.notes.append(alternate_note(definition, first))
            alternates += 1
        elif others.get(id(definition)):
            names = dict.fromkeys(e.name for e in others[id(definition)])
            also = ", ".join(f"{n!r} ({next(e.tech for e in others[id(definition)] if e.name == n)})" for n in names)
            spec.notes.append(f"Vitosoft also defines this field as {also}")
            hides = catalog.hide_rules(definition, device)
            if hides:
                spec.notes.append("Vitosoft hides this one when " + "; or when ".join(hides))

        # Writable operating-mode select: prepend the hardware caveat.
        if spec.platform == "select" and _is_mode_select(ev):
            spec.leading_comments = _mode_select_caveat() + spec.leading_comments
        # Fault / status / health registers -> Diagnostics category.
        if spec.platform in ("sensor", "binary_sensor", "text_sensor") and _is_diagnostic(ev) and not spec.entity_category:
            spec.diagnostic_after_name = True

        # The stable technical identifier as id: (the join key back to Viessmann).
        spec.id = _make_obj_id(ev.tech or ev.name, used_ids)

        # GWG: the access mode is half the datapoint's identity (see
        # FCREAD_TO_GWG_ACCESS), so it travels with the address. Emitted only
        # for the platforms whose schema accepts it. A writable datapoint names
        # both function codes: one mode drives both directions.
        access = _access_for(ev, protocol)
        if access == "rpc":
            # P300 remote procedure call reading: the access line and the call's
            # parameter travel with the address, like a GWG mode does.
            spec.access = access
            spec.access_source = ev.fc_read
            spec.prefix = _rpc_prefix(ev)
            spec.prefix_source = f"PrefixRead {ev.prefix_read}" if ev.prefix_read else None
            rpc_readings += 1
        elif access == "gfa":
            # A read in the burner control's address space (the KW telegram
            # 0x6B; a P300 hub drops to KW for it); its chips ride in the
            # `gfa=` tag.
            spec.access = access
            spec.access_source = ev.fc_read
            gfa_readings += 1
            gfa_chips_seen.update(catalog.gfa_chips(ev, device))
        elif access and spec.platform in ACCESS_PLATFORMS:
            spec.access = access
            spec.access_source = f"{ev.fc_read} / {ev.fc_write}" if _is_writable(ev, protocol) else ev.fc_read

        # Home Assistant picks the icon of a device_class; the others get one
        # from their Vitosoft token (ICON_RULES).
        if spec.icon is None and spec.device_class is None:
            spec.icon = _default_icon(ev.tech or "")

        _add_chunk(spec.platform, ev, render_entity_lines(spec))
        kept += 1
        real_entities += 1

    # Second pass: system and GFA fault history. The count of emitted real
    # entities is now known, so the generic system archive can be gated on it
    # (a device that emitted nothing real is not on Optolink).
    for ev in deferred_history:
        if real_entities == 0 and _error_history_slot(ev) is None:
            history_suppressed = True
            _leave(ev, "the system error history, on a unit without a datapoint Optolink reads")
            continue
        # The GENERIC system archive (ecnsysEventType~Error, slot None) is a
        # Vitotronic construct with fixed 16-bit slot addresses 0x7507 ..
        # 0x7558. Vitosoft links it to GWG device tokens too, but GWG addresses
        # a single byte, so none of its slots is expressible there. Per-unit
        # FehlerHis* archives (slot not None) are real device datapoints and go
        # through the address guard below.
        if protocol == PROTO_GWG and _error_history_slot(ev) is None:
            gwg_system_history_suppressed = True
            _leave(ev, "the system error history: its 16-bit slot addresses do not fit GWG")
            continue
        # Error-history slots are ordinary reads, so under GWG they carry their
        # access mode like anything else. An RPC array fans out by record index
        # instead of by address (_rpc_array_records).
        access = _access_for(ev, protocol)
        rpc_records = _rpc_array_records(ev, protocol)
        _leave(ev, "an error history whose slots are all taken or out of range")
        for entry in _error_history_entries(ev, lang, rpc_records):
            if entry["address"] is None:
                continue
            # Same 8-bit guard as the main pass.
            if protocol == PROTO_GWG and entry["address"] > 0xFF:
                dropped_wide_addr += 1
                continue
            # Same field identity as the main pass (_field_key), so a slot
            # whose address an ordinary datapoint already claimed is skipped. An
            # RPC record is identified by its index, like an RPC reading by its
            # prefix -- all thirty share the archive's address.
            if "prefix" in entry:
                key = (entry["address"], 0, 0, 0, "rpc", tuple(entry["prefix"]))
            else:
                key = (entry["address"], 0, 0, 0, access, ())
            if key in seen_addr:
                continue
            seen_addr.add(key)
            oid = _make_obj_id(entry["seed"], used_ids)
            if entry.get("gfa"):
                gfa_ids.append(oid)
            lines = _error_history_lines(
                entry,
                oid,
                codes_map,
                codes_note,
                gfa_map,
                gfa_note,
                access=access,
                fc_read=ev.fc_read,
            )
            _add_chunk("text_sensor", ev, lines)
            left_out.pop(ev.id, None)
            kept += 1
            real_entities += 1

    # GWG composites go into sections the catalog already has, ahead of the
    # entities they are built from.
    gwg_built = gwg_composites(buckets, lang) if protocol == PROTO_GWG else {}
    for platform, chunks in gwg_built.items():
        for chunk in chunks:
            buckets[platform].append((((), 0), "", ["  " + ln if ln else "" for ln in chunk]))
    renamed = _make_names_unique(buckets, lang, added_ids)
    built = composites(buckets, entity_events, lang) if protocol != PROTO_GWG else {}
    kept += sum(len(chunks) for made in (gwg_built, built) for chunks in made.values())

    out: list[str] = []
    out.append("# ============================================================")
    out.append(f"# vitohome package generated for device: {device}")
    short, product = catalog.product_for(device)
    if product or short:
        text = f"{product} [{short}]" if product and short else product or short
        for n, part in enumerate(textwrap.wrap(f"product (Vitosoft): {text}", 70)):
            out.append(("#   " if n else "# ") + part)
    out.append(f"# profile: {profile}   entities: {kept}")
    out.append("#")
    out.append("# Generated by scripts/gen_catalog.py from a Vitosoft XML export.")
    out.append("# Define the `vitohome:` hub and `uart:` in your device YAML and")
    out.append("# include this file via `packages:`. All entities but the unit's type and")
    out.append("# numbers and the last fault are disabled_by_default; enable the ones you")
    out.append("# want in Home Assistant.")
    out.append("#")
    if reachable_only:
        if protocol == PROTO_GWG:
            out.append(f"# FCRead filter ON (GWG): {dropped_unreachable} datapoint(s) whose access")
            out.append("# method is not one this engine can select via `access:` (KBUS_VIRTUAL_READ")
            out.append("# and friends) or is one no GWG unit answers (KMBUS_EEPROM_READ) were")
            out.append("# omitted. Re-run with --no-reachable-only to include them.")
        else:
            out.append(f"# FCRead filter ON: {dropped_unreachable} datapoint(s) whose access method this")
            out.append("# engine has no read for (PROZESS/KBUS/OT, and remote procedures")
            out.append("# that are neither a reading nor an action) were omitted as unreachable.")
            out.append("# Re-run with --no-reachable-only to include them.")
        out.append("#")
    if gwg_system_history_suppressed:
        out.append("# The generic system fault archive (0x7507..0x7558) is NOT emitted: those")
        out.append("# are fixed 16-bit Vitotronic addresses and GWG addresses a single byte,")
        out.append("# so no slot of it is reachable on this protocol.")
        out.append("#")
    if protocol == PROTO_GWG:
        out.append("# GWG catalog. Every entity carries `access:` -- the Vitosoft FCRead that")
        out.append("# selects the read TYPE byte. GWG's address space is PER ACCESS MODE, so")
        out.append("# address alone is NOT a datapoint identity here: dropping or changing an")
        out.append("# `access:` line silently points the entity at a different register.")
        out.append("# Writable datapoints are emitted as number/select/switch and write in the")
        out.append("# SAME `access:` mode they read in (Vitosoft pairs GWG reads and writes")
        out.append("# that way, e.g. EEPROM_READ with EEPROM_WRITE). Nothing on a GWG unit is")
        out.append("# writable in `physical` mode; the writable ones are `eeprom` and `be`.")
        out.append("# The KMBUS modes have no write TYPE byte at all and stay read-only.")
        out.append("#")
        out.append("# Only `eeprom` writes are confirmed on hardware: on one unit a coding was")
        out.append("# written twice and read back intact (docs/gwg_protocol.md). `be` answered")
        out.append("# 0xFF at every address tried, so a `be` write goes where nothing answers")
        out.append("# from. For the non-EEPROM write types the placement of the 0x04")
        out.append("# terminator is unsettled (see the hub's set_gwg_write_eot_before_payload()).")
        out.append("#")
        out.append("# On the read side `physical`, `virtual`, `eeprom`, `xram` and `port` have")
        out.append("# answered on hardware; not every mode answers on every unit. What each")
        out.append("# mode did on the units reported so far is in docs/gwg_protocol.md.")
        out.append("# Verify on the unit before relying on a value.")
        if dropped_wide_addr:
            out.append("#")
            out.append(f"# {dropped_wide_addr} datapoint(s) with an address above 0xFF were dropped")
            out.append("# (GWG addresses a single byte).")
        out.append("#")
    if rpc_readings:
        noun = "entity" if rpc_readings == 1 else "entities"
        out.append(f"# Remote procedure readings: {rpc_readings} {noun} read by P300 function code")
        out.append("# 0x07 (`access: rpc`), with the catalog's parameter (`prefix:`) where it has one.")
        out.append("# Procedures with an effect are never polled; they are the action buttons.")
        out.append("#")
    if gfa_readings:
        noun = "entity" if gfa_readings == 1 else "entities"
        out.append(f"# Burner control: {gfa_readings} {noun} read in the burner control's own")
        out.append("# address space (`access: gfa`, the KW telegram 0x6B; a P300 hub drops to")
        out.append("# KW for it, which costs seconds). Vitosoft lists them per burner-control")
        out.append("# chip -- the byte the hub logs at boot as GFA=0x.. -- and a few decode")
        out.append("# differently on different chips, so each carries a `gfa=` tag with the")
        if gfa_chips_seen:
            out.append(f"# chips that have it (here {', '.join(sorted(gfa_chips_seen))}). Keep the ones")
        else:
            out.append("# chips that have it. Keep the ones")
        out.append("# tagged with your unit's chip, and the untagged ones.")
        out.append("#")
    if tagged:
        out.append(f"# Metadata: {tagged} entities carry a `# vito:` line with Vitosoft's own")
        out.append("# grouping, for the catalog editor: circuit=hk1..hk6|dhw|solar|boiler|")
        out.append("# cascade|mbus (the menu they are in), level=td (shown at the service")
        out.append("# access level only), overview, quickcheck and trend (Vitosoft's overview")
        out.append("# screen, quick check and trend recorder), and gfa=<chips> (the burner-")
        out.append("# control chips a GFA datapoint is listed for). ESPHome ignores them.")
        out.append("#")
    if alternates:
        noun = "entity is" if alternates == 1 else "entities are"
        out.append(f"# Fields defined twice: {alternates} {noun} another Vitosoft definition of a")
        out.append("# field an entity before it reads, with a different coding address, unit,")
        out.append("# scale or width. They are read-only; each NOTE names the other definition")
        out.append("# and what in the export tells them apart. Which one applies shows on the")
        out.append("# unit.")
        out.append("#")
    if confirmed:
        noun = "entity carries" if confirmed == 1 else "entities carry"
        out.append(f"# Hardware findings: {confirmed} {noun} a `# confirmed:` line. The")
        out.append("# Vitosoft data was corrected or completed there from what a real unit")
        out.append("# showed; the line names it (scripts/vitocatalog/confirmed.toml).")
        out.append("#")
    if rpc_actions:
        noun = "procedure" if rpc_actions == 1 else "procedures"
        out.append(f"# Actions: {rpc_actions} {noun} (P300 function code 0x07) as `type: action`")
        out.append("# buttons, all disabled by default. Pressing one RUNS it on the controller.")
        out.append("# Read each one's name before you enable it.")
        out.append("#")
    if destructive_actions:
        noun = "procedure" if destructive_actions == 1 else "procedures"
        out.append(f"# Commented out: {destructive_actions} {noun} that reset settings or codings to their")
        out.append("# factory state or delete stored data (lists, error history, trend")
        out.append("# channels). Nothing undoes them. Uncomment one only to run it on purpose.")
        if not rpc_actions:
            out.append("# No other action is live here, so the `button:` line is commented out")
            out.append("# too: uncomment it with the action.")
        out.append("#")
    if hydro_programs:
        out.append(f"# Heat-pump weekly programs: {hydro_programs}, each as seven read-only raw day")
        out.append("# entities (Vitosoft HydroCT / HydroPhaseCT*: addressed per record, so a day")
        out.append("# starts at base + day * records-per-day). The export does not describe the")
        out.append("# record layout; the programs are shown as hex and not written.")
        out.append("#")
    if dropped_bare_actions:
        out.append(f"# Procedures omitted: {dropped_bare_actions} without a parameter at an address where")
        out.append("# the export calls others with one (e.g. 0xA050, whose parameter picks the")
        out.append("# function); called without it, the procedure would name no function.")
        out.append("#")
    if dropped_rpc_readings:
        out.append(f"# Remote procedure readings omitted: {dropped_rpc_readings} (the LON participant")
        out.append("# list and LON identity, read by P300 function code 0x07). Without a LON")
        out.append("# module they hold only the unit's own defaults. --profile full includes them.")
        out.append("#")
    if dropped_lon_inputs:
        out.append(f"# LON inputs omitted: {dropped_lon_inputs} network-variable input(s) (nvi*). A LON")
        out.append("# master writes them; without a LON module they hold no data (0xFF")
        out.append("# 'invalid'). --profile full includes them.")
        out.append("#")
    if history_suppressed:
        out.append("# System error history omitted: this unit has NO Optolink-reachable")
        out.append("# datapoints (KBUS/GFA/RPC-only device), so the generic 0x7507 fault")
        out.append("# archive can never answer. Re-run with --no-reachable-only to force it.")
        out.append("#")
    if renamed:
        out.append(f"# {renamed} entity name(s) say in parentheses what sets the entity apart, such as")
        out.append("# its heating circuit or its address: Vitosoft has the name more than once, and")
        out.append("# ESPHome requires a unique one per platform.")
        out.append("#")
    no_borders = sum(
        1
        for chunks in buckets.values()
        for _key, _label, lines in chunks
        if any(ln.strip() == NO_BORDERS_CAUTION[0] for ln in lines)
    )
    if no_borders:
        out.append(f"# WRITABLE WITHOUT A RANGE: {no_borders} datapoint(s) are writable in Vitosoft, but")
        out.append("# the export gives no usable borders for them. Each is emitted READ-ONLY")
        out.append("# under a CAUTION comment. Making one a `number` means choosing its")
        out.append("# range yourself, and nothing here checks it: confirm the range on the")
        out.append("# unit (or its service manual) first, and take extra care writing it.")
        out.append("#")
    if gwg_built:
        out.append("# Built from the codings (49) and (50): a burner hours sensor that reads")
        out.append("# both cells together, first in its section. Disabled by default, like")
        out.append("# the rest.")
        out.append("#")
    if built:
        out.append("# Built from the entities above: a DHW water_heater over its setpoint and")
        out.append("# temperature, and a climate per heating circuit over its room setpoint")
        out.append("# and operating mode, whose presets' heat/off come from Vitosoft's labels.")
        out.append("# All disabled by default, like the rest.")
        out.append("#")
    out.append("# VERIFY ON HARDWARE: not every address answers on every firmware.")
    out.append("# Run `esphome config` then `esphome compile`/`run` before relying")
    out.append("# on any value.")
    out.append("# ============================================================")
    out.append("")

    code_anchors: dict = {}  # codes block -> its YAML anchor (_share_codes_blocks)
    for platform in ("sensor", "binary_sensor", "number", "select", "switch", "text", "text_sensor", "button"):
        if buckets[platform]:
            # A section of commented-out entities only is a comment too: an empty
            # `button:` key is null, which ESPHome rejects.
            live = any(ln.startswith("  - ") for _k, _l, chunk in buckets[platform] for ln in chunk)
            out.append(f"{platform}:" if live else f"# {platform}:")
            last_label = None
            first = True
            for _key, label, chunk in sorted(buckets[platform], key=lambda c: c[0]):
                # One blank line between entities (not before the first in a
                # section, and before the group header rather than after it, so
                # a header stays attached to the block it introduces). YAML
                # ignores the blank lines; they keep long catalogs readable.
                if not first:
                    out.append("")
                first = False
                if order == "group" and label and label != last_label:
                    out.append(f"  # --- {label} ---")
                last_label = label
                out.extend(_share_codes_blocks(chunk, code_anchors))
            out.append("")

    for platform, chunks in built.items():
        out.append(f"{platform}:")
        for n, chunk in enumerate(chunks):
            if n:
                out.append("")
            out.extend("  " + ln for ln in chunk)
        out.append("")

    if comments:
        out.append("# --- datapoints needing custom decode (not auto-emitted) ---")
        out.extend(comments)
        out.append("")

    if stats is not None:
        stats["entities"] = kept
        stats["real_entities"] = real_entities  # emitted entities excluding the hub-fed device_id
        stats["comments"] = len(comments)
        stats["gfa_ids"] = gfa_ids
        stats["entity_rows"] = {oid: _rows_of(ev) for oid, ev in entity_events.items()}
        stats["left_out"] = left_out
        stats["protocol"] = protocol

    return "\n".join(out)
