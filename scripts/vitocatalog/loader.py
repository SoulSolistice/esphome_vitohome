"""Streaming Vitosoft XML parsers, text/unit resolution, and the Catalog class."""

from __future__ import annotations

import base64
import binascii
from collections import Counter, defaultdict
from dataclasses import replace
import os
import re
import struct
import sys
import xml.etree.ElementTree as ET

import units

from .confirmed import Finding, apply as apply_findings, define_event, resolve_add_source
from .constants import (
    _CONTAINER_PREFIXES,
    _FACTOR_PLACEHOLDERS,
    _WANTED_EXTENSIONS,
    _WANTED_ROWS,
    CIRCUIT_TAGS,
    COMMAND_STATE_ADDR,
    CULTURES,
    GFA_CHIP_ADDRESS,
    SYSTEM_MENU_TAGS,
)
from .identify import generic_of, resolve_device, resolve_pool
from .labels import Label, apply as apply_labels
from .models import Event, EventValue
from .row_fixes import fix_row
from .transforms import _gfa_decode_key, _rpc_selector_addresses


def _local(tag: str) -> str:
    """Local tag name, dropping any '{namespace}' prefix ElementTree adds."""
    return tag.rsplit("}", 1)[-1]


def _child(elem, name: str) -> str | None:
    """Text of the first direct child whose LOCAL name matches (namespace-safe)."""
    for c in elem:
        if _local(c.tag) == name:
            return None if c.text is None else c.text.strip()
    return None


def _intval(s) -> int | None:
    if s is None or s == "":
        return None
    try:
        return int(s, 0)
    except (ValueError, TypeError):
        try:
            return int(s)
        except (ValueError, TypeError):
            return None


def _hx(s) -> int | None:
    if not s:
        return None
    try:
        return int(s, 16)
    except (ValueError, TypeError):
        return None


def _f0(s) -> int | None:
    """An F0 / F0Till column: a DECIMAL integer (Vitosoft keeps it as Int32;
    ``30`` is 30, not 0x30 -- see identify.f0_value). Vitosoft's -1 means no F0."""
    if not s:
        return None
    try:
        v = int(s.strip(), 10)
    except (ValueError, TypeError, AttributeError):
        return None
    return v if v >= 0 else None


def _netbf_string(b: bytes, i: int) -> tuple[str, int]:
    """A .NET length-prefixed string at *i* (7-bit varint length, UTF-8):
    (text, index after it)."""
    n = shift = 0
    while True:
        c = b[i]
        i += 1
        n |= (c & 0x7F) << shift
        shift += 7
        if not c & 0x80:
            break
    return b[i : i + n].decode("utf-8"), i + n


# PrimitiveTypeEnum -> struct format, for the types table extensions box:
# Boolean, Double, Int32.
_NETBF_PRIMITIVES = {1: "<?", 6: "<d", 8: "<i"}


def _decode_ext_value(text: str | None) -> str | int | float | bool | None:
    """One ecnTableExtensionValue.InternalValue: Base64 of a .NET BinaryFormatter
    stream holding a single string, or a single boxed Int32 / Double / Boolean
    (the field's InternalDataType). None for anything else.

    After the 17-byte header comes one record: 0x06 BinaryObjectString (object
    id, then the string), or 0x04 SystemClassWithMembersAndTypes for a boxed
    primitive (object id, class name, one member name, its binary type
    Primitive and primitive type, then the value)."""
    try:
        b = base64.b64decode((text or "").strip(), validate=True)
        if len(b) < 18 or b[0] != 0x00:
            return None
        i = 17
        if b[i] == 0x06:
            return _netbf_string(b, i + 5)[0]
        if b[i] != 0x04:
            return None
        _cls, i = _netbf_string(b, i + 5)
        if struct.unpack_from("<i", b, i)[0] != 1:
            return None
        _member, i = _netbf_string(b, i + 4)
        fmt = _NETBF_PRIMITIVES.get(b[i + 1]) if b[i] == 0x00 else None
        return struct.unpack_from(fmt, b, i + 2)[0] if fmt else None
    except (binascii.Error, IndexError, struct.error, UnicodeDecodeError, ValueError):
        return None


def _hexaddr(s) -> int | None:
    """Parse an access-layer address like '0x0886' (or '0886')."""
    if not s:
        return None
    try:
        return int(s.strip(), 16)
    except (ValueError, TypeError):
        return None


def _address_from_token(token: str) -> int | None:
    """Optolink address from a token like 'BetriebsstundenBrennerGWG~0x0886'."""
    if token and "~" in token:
        tail = token.rsplit("~", 1)[1]
        try:
            return int(tail, 16)
        except ValueError:
            return None
    return None


def _address_from_name(name: str) -> int | None:
    return _address_from_token(name)


def _strip_default_ns(text: str) -> str:
    """Drop the default xmlns so plain local-name lookups work everywhere."""
    return re.sub(r'\sxmlns="[^"]+"', "", text)


def _read_text(path: str) -> str:
    with open(path, "rb") as fh:
        raw = fh.read()
    enc = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8"
    return raw.decode(enc, errors="replace")


def _xml_root_from_path(path: str):
    """Parse an XML file (UTF-8 or UTF-16) into an ElementTree root.

    The text is decoded first (_read_text), so its XML declaration -- which may
    name an encoding the decoded str no longer has -- is dropped before
    ET.fromstring. Namespaced tags are matched by local name (_local)."""
    text = _read_text(path)
    text = re.sub(r"^<\?xml[^>]*\?>", "", text, count=1).lstrip()
    return ET.fromstring(text)


def _find_file(data_dir: str, *names: str) -> str | None:
    for n in names:
        p = os.path.join(data_dir, n)
        if os.path.exists(p):
            return p
    return None


def _find_dpdefinitions(data_dir: str) -> str | None:
    hits = [
        os.path.join(dirpath, f)
        for dirpath, _dirs, files in os.walk(data_dir)
        for f in files
        if re.match(r"DPDefinitions.*\.xml$", f, re.IGNORECASE)
    ]
    return min(hits) if hits else None


# --- text / unit resolution ------------------------------------------------


def _without_csv_quotes(text: str) -> str:
    # Some English texts still carry the quoting of the CSV file they came from:
    # "Flag ""Restart""" with the outer quotes, or one left at the end.
    if len(text) > 1 and text[0] == text[-1] == '"' and '"' not in text[1:-1].replace('""', ""):
        return text[1:-1].replace('""', '"')
    return text[:-1] if text.count('"') == 1 and text.endswith('"') else text


def _without_shouting(text: str) -> str:
    """ "HEATING CIRCUIT PUMP M2" as "Heating circuit pump M2": a few English names
    are in capitals throughout, "Heating circuit pump M3" beside them is not."""
    if re.search(r"[a-z]", text) or not re.search(r"[A-Z]{5}", text):
        return text
    words = [w if re.search(r"\d", w) or len(w) < 4 else w.lower() for w in text.split(" ")]
    return " ".join([words[0].capitalize(), *words[1:]])


def _load_textresources(path: str | None, culture: str = "de") -> dict[str, str]:
    """Build {Label: Value} from Textresource.xml, preferring *culture*."""
    if not path:
        return {}
    try:
        root = _xml_root_from_path(path)
    except ET.ParseError:
        return {}
    want = CULTURES.get(culture, "1")
    primary: dict[str, str] = {}
    fallback: dict[str, str] = {}
    for e in root.iter():
        if _local(e.tag) == "TextResource":
            lab = e.attrib.get("Label")
            val = e.attrib.get("Value")
            if lab is None or val is None:
                continue
            val = _without_csv_quotes(val)
            if culture != "de" and ".eventtype.name." in lab:
                val = _without_shouting(val)
            fallback.setdefault(lab, val)
            if e.attrib.get("CultureId") == want:
                primary[lab] = val
    out = dict(fallback)
    out.update(primary)
    return out


def _overlay(base: dict, top: dict) -> dict:
    """base updated with top, except that an EMPTY value in top never hides a
    real one below it (English leaves e.g. ecnUnit.sech and many option labels
    empty)."""
    out = dict(base)
    for k, v in top.items():
        if v or k not in out:
            out[k] = v
    return out


def _load_text_layers(data_dir: str, culture: str = "de") -> tuple[dict, dict]:
    """(textmap, german) for *culture*, layered per label, lowest first:

    1. German: the slim ``Textresource.xml`` (~350 UI strings per culture), then
       ``Textresource_de.xml`` -- German is Vitosoft's base language and the
       only one every label exists in;
    2. the slim file's strings in *culture*;
    3. ``Textresource_<culture>.xml``.

    A label missing (or empty) in the chosen language therefore falls back to
    German for that one label, never to the raw key. ``german`` is layer 1
    alone, used where the text must not vary with the language (unit fallback).
    """
    slim_path = _find_file(data_dir, "Textresource.xml")
    german = _overlay(
        _load_textresources(slim_path, "de"),
        _load_textresources(_find_file(data_dir, "Textresource_de.xml"), "de"),
    )
    if culture == "de":
        return dict(german), german
    # The chosen language on top of German: its slim UI strings, then its full file.
    textmap = _overlay(german, _load_textresources(slim_path, culture))
    textmap = _overlay(
        textmap,
        _load_textresources(_find_file(data_dir, f"Textresource_{culture}.xml"), culture),
    )
    return textmap, german


def _lookup_label(raw: str, textmap: dict) -> str:
    """The Textresource text for an @@-prefixed label, or '' if there is none.

    DPDefinitions names an option ``@@viessmann.eventvaluetype.name.<X>~<N>``
    while the text files key it ``viessmann.eventvaluetype.<X>~<N>`` -- no
    ``.name.`` -- so both spellings are tried. Event names carry ``.name.`` in
    both places and resolve on the first try."""
    if not raw or not raw.startswith("@@"):
        return ""
    key = raw[2:]
    for k in (key, key.replace(".name.", ".", 1)):
        if textmap.get(k):
            return textmap[k]
    return ""


def _resolve_label(raw: str, textmap: dict) -> str:
    """Resolve a possibly @@-prefixed label. Without a text for it, trim the
    ``viessmann.<cat>.`` prefix so an enum option reads as ``Name~N`` rather
    than the full key."""
    if not raw:
        return raw
    if raw.startswith("@@"):
        hit = _lookup_label(raw, textmap)
        if hit:
            return hit
        key = raw[2:]
        return re.sub(r"^viessmann\.[a-z]+\.(name\.)?", "", key) or key
    return raw


def _menu_paths(path: str) -> list[str]:
    """A menu and the menus above it, outermost first. The device token, and
    "ecnsysEventTypeGroup" before it, is not a menu."""
    segs = path.split("~")
    first = 3 if segs[0] == "ecnsysEventTypeGroup" else 2
    return ["~".join(segs[:n]) for n in range(first, len(segs) + 1)]


def _menu_segments(path: str) -> str:
    """A menu's path without the device: "10_Bedienung_A1~20_Warmwasser"."""
    return path.split("~", 2 if path.startswith("ecnsysEventTypeGroup~") else 1)[-1]


def _segment_name(path: str) -> str:
    """ "VScotHO1_72~10_Bedienung_A1" -> "Bedienung A1"."""
    return re.sub(r"^\d+_", "", path.rsplit("~", 1)[-1]).replace("_", " ").strip()


def _with_state_rows(events: list[Event]) -> list[Event]:
    """*events*, each mode command with its state register where the device has
    a row for one."""
    have = {ev.address for ev in events if ev.address is not None}
    return [
        replace(ev, state_address=state) if (state := COMMAND_STATE_ADDR.get(ev.address)) in have else ev for ev in events
    ]


def _resolve_unit(raw: str, german: dict) -> str:
    """The unit SYMBOL for a raw Vitosoft unit token (units.py). Never the
    translated label: that differs by language and is not a symbol. A token
    units.py does not know falls back to its German label, then to the bare
    token -- tests/unit/test_units.py keeps the table complete for the export."""
    if not raw:
        return ""
    row = units.lookup(raw)
    if row is not None:
        return row[0]
    key = raw.removeprefix("@@")
    if german.get(key):
        return german[key]
    if raw.startswith("ecnUnit."):
        return raw[len("ecnUnit.") :]
    return raw


def _readable(label: str) -> str:
    """Recover the Viessmann technical id from a display-name label (as the
    reference PrintEventsForDatapoint.py _readable does). Names are referenced
    as '@@viessmann.<type>.name.<TECH>'; without a text for that key, <TECH> is
    shown instead of the raw '@@...'. Already-resolved (non-@@) values pass
    through unchanged."""
    if not isinstance(label, str) or not label.startswith("@@"):
        return label
    s = label[2:]
    if s.startswith("BatteryEnergyStorageSystem."):  # .Battery.StateOfCharge -> Battery state of charge
        words = re.findall(r"[A-Z]{2,}(?![a-z])|[A-Z][a-z]*\d*", s.split(".", 1)[1])
        return " ".join([words[0], *(w if w.isupper() else w.lower() for w in words[1:])])
    if ".name." in s:  # ...eventtype.name.Outside_Temp -> Outside_Temp
        return s.split(".name.", 1)[1]
    parts = s.split(".")  # ...eventvaluetype.K52_KonfiWeiche~0 -> K52_KonfiWeiche~0
    if len(parts) >= 3 and parts[0] in ("viessmann", "econtrolnet"):
        return ".".join(parts[2:])
    return s


def _friendly(label: str, textmap: dict | None = None) -> str:
    """Friendly entity name (as the reference PrintEventsForDatapoint.py
    _friendly does): a resolved translation verbatim, else the technical id with
    '_' -> spaces. Deliberately light -- camelCase / coding-prefix compounds
    (A1M1, K00_, WW, RT) are kept, so a real translation stays preferable where
    clean labels matter. The stable technical id is carried separately as the
    entity ``id:``."""
    if textmap and isinstance(label, str) and label.startswith("@@"):
        hit = textmap.get(label[2:])
        if hit:
            return hit
    if isinstance(label, str) and label and not label.startswith("@@"):
        # A real translation passes through; a raw "Tech~0xADDR" token (fixture
        # style) is humanised like the technical-id fallback.
        if "~0x" in label:
            return label.split("~", 1)[0].replace("_", " ").strip()
        return label
    return _readable(label).replace("_", " ").strip()


def _tech_id(name_field: str, token: str) -> str:
    """Stable technical identifier (the join key back to Viessmann; drives id:).
    Prefers the Address token stem -- the literal key into ecnEventType.xml --
    and falls back to the @@ display-name key only when no token is present."""
    if token:
        stem = token.split("~", 1)[0].strip()
        if stem:
            return stem
    if name_field and name_field.startswith("@@"):
        return _readable(name_field)
    if name_field and not name_field.startswith(("viessmann.", "econtrolnet.")):
        return name_field.split("~", 1)[0]
    return name_field or ""


# --- access + identification loaders ---------------------------------------


def _load_access(path: str | None) -> dict[str, dict]:
    """token (<ID>) -> access dict from ecnEventType.xml. {} if absent."""
    if not path:
        return {}
    acc: dict[str, dict] = {}
    for e in _xml_root_from_path(path).iter():
        if _local(e.tag) == "EventType":
            i = _child(e, "ID")
            if not i:
                continue
            acc[i] = {
                "address": _child(e, "Address"),
                "block_length": _child(e, "BlockLength"),
                "byte_length": _child(e, "ByteLength"),
                "bit_length": _child(e, "BitLength"),
                "bit_position": _child(e, "BitPosition"),
                "byte_position": _child(e, "BytePosition"),
                "conversion": _child(e, "Conversion"),
                "conversion_factor": _child(e, "ConversionFactor"),
                "conversion_offset": _child(e, "ConversionOffset"),
                "block_factor": _child(e, "BlockFactor"),
                "mapping_type": _child(e, "MappingType"),
                "lower_border": _child(e, "LowerBorder"),
                "upper_border": _child(e, "UpperBorder"),
                "stepping": _child(e, "Stepping"),
                "unit": _child(e, "Unit"),
                "fc_read": _child(e, "FCRead"),
                "fc_write": _child(e, "FCWrite"),
                "prefix_read": _child(e, "PrefixRead"),
                "prefix_write": _child(e, "PrefixWrite"),
                "parameter_type": _child(e, "Parameter"),
            }
    return acc


def _load_identification(path: str | None) -> list[dict]:
    """List of identification rows from ecnDataPointType.xml. [] if absent."""
    if not path:
        return []
    rows: list[dict] = []
    for e in _xml_root_from_path(path).iter():
        if _local(e.tag) in ("DataPointType", "ecnDataPointType"):
            tok = _child(e, "ID") or _child(e, "Address")
            if not tok:
                continue
            ident = _child(e, "Identification")
            ext = _child(e, "IdentificationExtension")
            extt = _child(e, "IdentificationExtensionTill")
            rows.append(
                {
                    "token": tok,
                    "Identification": ident,
                    "IdentificationExtension": ext,
                    "IdentificationExtensionTill": extt,
                    "ident": _hx(ident),
                    "ext": _hx(ext),
                    "extt": _hx(extt),
                    "f0": _f0(_child(e, "F0")),
                    "f0t": _f0(_child(e, "F0Till")),
                    # Vitosoft's fault-code family: 1 Default (Vitotronic),
                    # 2 Vitocom, 3 heat pump, 4 BHKW, 6 WPR3, 7 Vitotwin; absent
                    # on M-Bus/GWG/gateway rows. Gates the generic fault texts.
                    "error_type": _child(e, "ErrorType"),
                }
            )
    return rows


# --- Catalog ---------------------------------------------------------------


def _id_or_none(value: str | None) -> str:
    """A row Id, "" for the export's "none" (-1 or empty)."""
    return "" if value in (None, "", "-1") else value


def _rule_hides(kind: int, tests: list[tuple[int, int]], value: int) -> bool:
    """Whether a display rule holds for *value*: kind 1 joins its tests with AND,
    kind 2 with OR; a test is (0 ==, 1 !=) against a value."""
    held = [(value == v) if op == 0 else (value != v) for op, v in tests]
    return all(held) if kind == 1 else any(held)


class Catalog:
    """Parsed Vitosoft export: device types + events (merged with the access
    layer) + value types + identification."""

    generic_of = staticmethod(generic_of)

    def __init__(
        self,
        types: dict,
        dp_name: dict,
        links: dict,
        raw_events: dict,
        vlinks: dict,
        raw_values: dict,
        access: dict,
        ident_rows: list[dict],
        textmap: dict,
        groups: dict | None = None,
        glinks: dict | None = None,
        german: dict | None = None,
        culture: str = "de",
        ext: dict | None = None,
        rules: dict | None = None,
    ):
        self.devices = types  # token -> datapoint-type Id
        # Display rules: "groups" rule id -> {"kind", "parent", "group", "event"}
        # (ecnDisplayConditionGroup: the menu or datapoint it hides), and
        # "conditions" rule id -> [{"event", "value", "op"}] (ecnDisplayCondition).
        self._rules = rules or {}
        self._chip_menus: tuple | None = None  # see _chip_rules()
        self._rule_index: tuple | None = None  # see hide_rules()
        # Decoded table-extension values (_WANTED_EXTENSIONS):
        # (TableName, FieldName) -> {row Id: value}.
        self._ext = ext or {}
        self._dp_name = dp_name  # Id -> display name
        self._links = links  # dp_id -> [event_id]
        self._vlinks = vlinks  # event_id -> [value_id]
        self._access = access  # token -> access dict
        self._ident = ident_rows
        self._text = textmap
        # German layers only: the unit fallback must not vary with the language.
        self._german = german if german is not None else textmap
        self._fault_index: tuple[dict, dict, dict] | None = None  # built on first use, see fault_texts()
        self.culture = culture
        # Vitosoft navigation tree (ecnEventTypeGroup): group id -> {"path":
        # readable "TOKEN~10_Bedienung_A1~20_Warmwasser", "name": the label key,
        # "dp": DataPointTypeId, "order": OrderIndex}; glinks: event id ->
        # [(group id, EventTypeOrder)].
        # Used by --order group and by the menu datapoints (_menu_events_by_dp).
        self._groups = groups or {}
        self._glinks = glinks or {}
        # Whether events_for() adds the datapoints a device carries only in its
        # own menu tree (see _menu_events_by_dp). On by default; the CLI's
        # --no-menu-datapoints turns it off.
        self.menu_datapoints = True
        self._menu_cache: dict | None = None
        self._menu_cache_sig: tuple[int, int] | None = None
        self._group_cache: dict = {}
        self._menu_titles: tuple | None = None  # see menu_title()
        self._rpc_selectors: frozenset | None = None  # see rpc_selector_addresses()
        self._tag_index: dict | None = None  # see tags_for()
        self._gfa_chip_index: dict = {}  # dp_id -> field -> chips; see gfa_chips()
        self._values = {vid: self._mk_value(f) for vid, f in raw_values.items()}
        self._events = {eid: self._mk_event(eid, f) for eid, f in raw_events.items()}
        self._findings: list[Finding] = []  # see use_findings()
        self._labels: list[Label] = []  # see use_labels()

    def use_labels(self, labels: list[Label]) -> list[str]:
        """Apply the manuals' *labels* in events_for() from now on, after the
        findings. Returns a warning per device token a label names that this
        export does not carry."""
        self._labels = list(labels)
        return [
            f"label {lab.tech}: device {dev} is not in this export, skipped"
            for lab in self._labels
            for dev in lab.devices
            if dev != "*" and dev not in self.devices
        ]

    def use_findings(self, findings: list[Finding]) -> list[str]:
        """Apply *findings* in events_for() from now on. Returns a warning per
        device token a finding names that this export does not carry; every
        other defect raises FindingError on first use of the device."""
        self._findings = list(findings)
        return [
            f"finding {f.tech}: device {dev} is not in this export, skipped"
            for f in self._findings
            for dev in f.devices
            if dev not in self.devices
        ]

    def _raw_events_for(self, device_token: str) -> list[Event]:
        dp_id = self.devices.get(device_token)
        if dp_id is None:
            return []
        ids = list(self._links.get(dp_id, []))
        if self.menu_datapoints:
            seen = set(ids)
            ids += [e for e in self._menu_events_by_dp().get(dp_id, ()) if e not in seen]
        out: list[Event] = []
        for ev_id in ids:
            ev = self._events.get(ev_id)
            if ev is None:
                continue
            if not ev.values and ev_id in self._vlinks:
                ev.values = [self._values[vid] for vid in self._vlinks[ev_id] if vid in self._values]
            out.append(ev)
        return out

    def _add_source(self, finding: Finding) -> Event:
        candidates = [e for e in self._events.values() if e.tech == finding.tech]
        for ev in candidates:
            if not ev.values and ev.id in self._vlinks:
                ev.values = [self._values[vid] for vid in self._vlinks[ev.id] if vid in self._values]
        from_events = None
        if finding.from_device:
            from_events = self._raw_events_for(finding.from_device) if finding.from_device in self.devices else None
        return resolve_add_source(finding, candidates, from_events)

    def _define(self, finding: Finding) -> Event:
        in_export = any(e.tech == finding.tech for e in self._events.values())
        return define_event(finding, self.culture, in_export)

    def product_for(self, device_token: str) -> tuple[str, str]:
        """(ShortName, ProductName) Vitosoft gives a datapoint type, "" each when
        it gives none (about half the types): "VT 200 (HO1C)", "Vitodens 3xx-W/F
        mit Vitotronic 200 (Typ HO1C), ...". German in every language."""
        dp_id = self.devices.get(device_token)
        short = self._ext.get(("ecnDatapointType", "ShortName"), {}).get(dp_id, "")
        product = self._ext.get(("ecnDatapointType", "ProductName"), {}).get(dp_id, "")
        return " ".join(str(short).split()), " ".join(str(product).split())

    def _build_tag_index(self) -> dict:
        """(dp_id, event id) -> set of tags, from the menus each device hangs the
        event on (ecnEventTypeEventTypeGroupLink), in one pass over all links:

        * circuit -- LogicalGroupMapping of the menu, or of its nearest ancestor
          that has one (Vitosoft sets it on the menus right below a section and
          leaves their children unset); 0 or a value CIRCUIT_TAGS lacks gives none;
        * a flag per system menu in SYSTEM_MENU_TAGS, for a menu under the
          device's own ecnsysEventTypeGroup~<token>~<kind>."""
        mapping = self._ext.get(("ecnEventTypeGroup", "LogicalGroupMapping"), {})

        def system_flag(gid: str) -> str | None:
            """The flag of a system menu ("" for one without), None otherwise."""
            parts = self._groups[gid]["path"].split("~")
            if parts[0] == "ecnsysEventTypeGroup" and len(parts) >= 3:
                return SYSTEM_MENU_TAGS.get(parts[2], "")
            return None

        def circuit(gid: str) -> str | None:
            """The circuit tag of a menu that sets one ("" for 0), None otherwise."""
            if gid not in mapping:
                return None
            tag = CIRCUIT_TAGS.get(mapping[gid])
            return "circuit=" + tag if tag else ""

        def resolve(gid: str, own, memo: dict, seen: tuple = ()) -> str:
            """*own*'s answer for the menu, else its parent's ("" at the top)."""
            if gid in memo:
                return memo[gid]
            if gid not in self._groups or gid in seen:  # a ParentId cycle reads as untagged
                return ""
            answer = own(gid)
            if answer is None:
                answer = resolve(self._groups[gid]["parent"], own, memo, (*seen, gid))
            memo[gid] = answer
            return answer

        flags: dict = {}
        circuits: dict = {}
        index: dict = defaultdict(set)
        for eid, links in self._glinks.items():
            for gid, _order in links:
                dp_id = self._groups.get(gid, {}).get("dp")
                if not dp_id:
                    continue
                found = index[(dp_id, eid)]
                for tag in (resolve(gid, system_flag, flags), resolve(gid, circuit, circuits)):
                    if tag:
                        found.add(tag)
        return index

    def tags_for(self, ev: Event, device_token: str) -> list[str]:
        """The metadata tags of one event on one device, in output order:
        ``circuit=hk1,hk2`` (several when Vitosoft shows it under several
        circuits), ``level=td``, then the flags ``overview``, ``quickcheck``
        (ecnEventType Option "Schnellcheck"; the device's own Quickcheck menu is
        empty throughout the export) and ``trend``. The renderer writes them as
        one ``# vito:`` comment above the entity (TAG_PREFIX)."""
        if self._tag_index is None:
            self._tag_index = self._build_tag_index()
        found = set(self._tag_index.get((self.devices.get(device_token), ev.id), ()))
        if "schnellcheck" in str(self._ext.get(("ecnEventType", "Option"), {}).get(ev.id, "")).lower():
            found.add("quickcheck")
        circuits = sorted(
            (t.split("=", 1)[1] for t in found if t.startswith("circuit=")),
            key=lambda c: list(CIRCUIT_TAGS.values()).index(c),
        )
        out = ["circuit=" + ",".join(circuits)] if circuits else []
        out += [t for t in ("level=td", "overview", "quickcheck", "trend") if t in found]
        chips = self.gfa_chips(ev, device_token)
        if chips:
            out.append("gfa=" + ",".join(chips))
        return out

    def _chip_rules(self) -> tuple[dict[str, frozenset[str]], dict[str, frozenset[str]], dict[str, frozenset[str]]]:
        """The burner-control chips (hex bytes) Vitosoft shows a menu for, by
        menu group id, and a datapoint for, by event id (six OEFA datapoints
        carry a rule of their own). Only rules that test nothing but the chip
        byte P80 (GFA_CHIP_ADDRESS, ``==``/``!=``); a chip counts when no rule
        hides it. The chips are those the rules name. Third, by menu name, the
        chips for a menu without a rule."""
        if self._chip_menus is not None:
            return self._chip_menus
        groups = self._rules.get("groups", {})
        conditions = self._rules.get("conditions", {})
        nested = {g["parent"] for g in groups.values() if g["parent"]}
        by_dest: dict[tuple[str, str], list] = defaultdict(list)
        named: set[int] = set()
        for rid, g in groups.items():
            conds = conditions.get(rid, ())
            if not conds or rid in nested or g["parent"]:
                continue
            tests = []
            for c in conds:
                ev = self._events.get(c["event"])
                val = self._values.get(c["value"])
                if (
                    ev is None
                    or ev.address != GFA_CHIP_ADDRESS
                    or (ev.fc_read or "").strip().lower() != "gfa_read"
                    or c["op"] not in (0, 1)
                    or val is None
                    or val.enum_address_value is None
                ):
                    break
                tests.append((c["op"], val.enum_address_value))
            else:
                dest = ("menu", g["group"]) if g["group"] else ("event", g["event"])
                if dest[1]:
                    by_dest[dest].append((g["kind"], tests))
                    named.update(v for _op, v in tests)
        menus: dict[str, frozenset[str]] = {}
        events: dict[str, frozenset[str]] = {}
        for (kind, key), rules in by_dest.items():
            chips = frozenset(f"{v:02X}" for v in named if not any(_rule_hides(k, t, v) for k, t in rules))
            (menus if kind == "menu" else events)[key] = chips
        # A menu the export gives no rule (the OEFA menu of VPlusHC1_20, the ViCC
        # one of VScotHO1_200_11) takes the chips every device that has a rule
        # for a menu of that name shows it for.
        by_name: dict[str, frozenset[str]] = {}
        for gid, chips in menus.items():
            name = self._groups.get(gid, {}).get("path", "").rsplit("~", 1)[-1]
            by_name[name] = by_name[name] & chips if name in by_name else chips
        self._chip_menus = (menus, events, by_name)
        return self._chip_menus

    def in_menu(self, ev: Event, device_token: str) -> bool:
        """Whether Vitosoft shows *ev* in a menu of the device."""
        dp_id = self.devices.get(device_token)
        eid = getattr(ev, "group_of", "") or ev.id
        return any(self._groups.get(gid, {}).get("dp") == dp_id for gid, _order in self._glinks.get(eid, ()))

    def hide_rules(self, ev: Event, device_token: str) -> list[str]:
        """Vitosoft's display rules that hide *ev* on the device: its own and
        those of the menus it sits in, up the tree. Each as text, the
        conditions joined by "and" (all must hold) or "or" (one must):
        "Ecotronic_Beschickungsschema != 4"."""
        if self._rule_index is None:
            by_event: dict[str, list[str]] = defaultdict(list)
            by_group: dict[str, list[str]] = defaultdict(list)
            for rid, g in self._rules.get("groups", {}).items():
                if g["event"]:
                    by_event[g["event"]].append(rid)
                if g["group"]:
                    by_group[g["group"]].append(rid)
            self._rule_index = (by_event, by_group)
        by_event, by_group = self._rule_index
        dp_id = self.devices.get(device_token)
        rids = list(by_event.get(ev.id, ()))
        for gid, _order in self._glinks.get(ev.id, ()):
            if self._groups.get(gid, {}).get("dp") != dp_id:
                continue
            seen: set[str] = set()
            while gid and gid not in seen:
                seen.add(gid)
                rids += by_group.get(gid, ())
                gid = _id_or_none(self._groups.get(gid, {}).get("parent"))
        out: list[str] = []
        for rid in dict.fromkeys(rids):
            text = self._rule_text(rid)
            if text and text not in out:
                out.append(text)
        return out

    def _rule_text(self, rid: str) -> str:
        ops = {0: "==", 1: "!=", 2: ">", 4: "<"}
        parts = []
        for c in self._rules.get("conditions", {}).get(rid, ()):
            ev = self._events.get(c["event"])
            val = self._values.get(c["value"])
            if ev is None or val is None or c["op"] not in ops:
                continue
            parts.append(f"{ev.tech or ev.name} {ops[c['op']]} {val.enum_address_value}")
        joiner = " and " if self._rules["groups"][rid]["kind"] == 1 else " or "
        return joiner.join(parts)

    def _group_chips(self, gid: str) -> frozenset[str]:
        """The chips of the nearest menu at or above *gid* that has chip rules,
        else of the nearest whose name another device's rules give chips."""
        menus, _events, by_name = self._chip_rules()
        chain: list[str] = []
        while gid and gid not in chain:
            if gid in menus:
                return menus[gid]
            chain.append(gid)
            gid = _id_or_none(self._groups.get(gid, {}).get("parent"))
        for gid in chain:
            name = self._groups.get(gid, {}).get("path", "").rsplit("~", 1)[-1]
            if name in by_name:
                return by_name[name]
        return frozenset()

    def gfa_chips(self, ev: Event, device_token: str) -> tuple[str, ...]:
        """The burner-control chips (hex bytes, "24") whose process-value menu on
        this device lists a GFA_READ datapoint (_chip_rules), for its ``gfa=``
        tag. The union over the device's GFA rows for the same field that decode
        alike (_gfa_decode_key): the renderer folds those into one entity, so its
        tag has to cover every one of them -- 0x4006 is VSKO_Scot_CES_P6 in four
        chips' menus and VSKO_Scot_P6 in the fifth. () for anything else, and for
        a GFA datapoint in no chip's menu, which applies whatever the chip."""
        if (getattr(ev, "fc_read", "") or "").strip().lower() != "gfa_read":
            return ()
        dp_id = self.devices.get(device_token)
        if dp_id is None:
            return ()
        index = self._gfa_chip_index.get(dp_id)
        if index is None:
            index = defaultdict(set)
            for e in self.events_for(device_token):
                if (e.fc_read or "").strip().lower() != "gfa_read":
                    continue
                for gid, _order in self._glinks.get(e.id, ()):
                    g = self._groups.get(gid)
                    if g and g["dp"] == dp_id:
                        chips = self._group_chips(gid)
                        own = self._chip_rules()[1].get(e.id)
                        index[self._gfa_field(e)].update(chips & own if own is not None else chips)
            self._gfa_chip_index[dp_id] = index
        return tuple(sorted(index.get(self._gfa_field(ev), ())))

    @staticmethod
    def _gfa_field(ev: Event) -> tuple:
        return (ev.address, ev.byte_position or 0, ev.bit_position or 0, _gfa_decode_key(ev))

    def _own_menu_title(self, path: str, names: dict[str, str], textmap: dict) -> str:
        """The text Vitosoft has for the menu at *path*, or ''."""
        keys = (names.get(path, "").removeprefix("@@"), f"viessmann.eventtypegroup.name.{path}", path)
        return " ".join(next((t for k in keys if k and (t := textmap.get(k))), "").split())

    def menu_title(self, path: str) -> str:
        """The title of the menu at *path* ("VScotHO1_72~10_Bedienung_A1") in
        the catalog's language: the menu's own text; else the text most devices
        have for the same menu, or for a menu of the same name; else the name
        ("Bedienung A1")."""
        if self._menu_titles is None:
            names = {g["path"]: g.get("name", "") for g in self._groups.values()}
            same_menu: dict = defaultdict(Counter)
            same_name: dict = defaultdict(Counter)
            for p in sorted({m for path in names for m in _menu_paths(path)}):
                title = self._own_menu_title(p, names, self._text)
                if not title:
                    continue
                same_menu[_menu_segments(p)][title] += 1
                for name in {_segment_name(p), self._own_menu_title(p, names, self._german)}:
                    same_name[name][title] += 1
            self._menu_titles = (names, same_menu, same_name)
        names, same_menu, same_name = self._menu_titles
        if title := self._own_menu_title(path, names, self._text):
            return title
        for texts in (same_menu.get(_menu_segments(path)), same_name.get(_segment_name(path))):
            if texts:
                title, count = texts.most_common(1)[0]
                if 2 * count > texts.total():
                    return title
        return _segment_name(path)

    def group_for(self, ev: Event, device_token: str) -> tuple[tuple, str]:
        """(sort_key, label) of the event's Vitosoft navigation group for this
        device, from ecnEventTypeGroup. The group's Address embeds the full
        readable path ("VScotHO1_72~10_Bedienung_A1~20_Warmwasser"); its
        numeric segment prefixes carry Vitosoft's intended ordering, so the raw
        segments are the sort key (all-str tuple; EventTypeOrder appended
        zero-padded to order entities within a group). The label is the titles
        of the menus on the path. Events without a group sort last. A datapoint
        added by a finding takes the group of its ``group_of`` event."""
        dp_id = self.devices.get(device_token)
        eid = getattr(ev, "group_of", "") or ev.id
        cache_key = (eid, dp_id)
        hit = self._group_cache.get(cache_key)
        if hit is not None:
            return hit
        best = None
        for gid, ev_order in self._glinks.get(eid, ()):
            g = self._groups.get(gid)
            if not g or g["dp"] != dp_id:
                continue
            segs = tuple(g["path"].split("~")[1:])
            if not segs:
                continue
            cand = (segs, ev_order, g["path"])
            if best is None or cand < best:
                best = cand
        if best is None:
            label = "(ohne Gruppenzuordnung)" if self.culture == "de" else "(in no menu)"
            out = (("~ohne_gruppe", "~"), label)  # '~' > alnum -> sorts last
        else:
            segs, ev_order, path = best
            titles: list[str] = []
            for menu in _menu_paths(path):
                title = self.menu_title(menu)
                if not titles or titles[-1] != title:
                    titles.append(title)
            out = (segs + (f"{ev_order:06d}",), " / ".join(titles))
        self._group_cache[cache_key] = out
        return out

    def _mk_value(self, f: dict) -> EventValue:
        return EventValue(
            name=_resolve_label(f.get("Name", ""), self._text),
            enum_address_value=_intval(f.get("EnumAddressValue")),
            enum_replace_value=_resolve_label(f.get("EnumReplaceValue", ""), self._text),
            description=(f.get("Description", "") or "").strip(),
            # German needs no translation: Description is German already, and
            # more specific than the UI label (see _enum_options).
            label="" if self.culture == "de" else _lookup_label(f.get("Name", ""), self._text),
            label_de=_lookup_label(f.get("Name", ""), self._german),
            unit=_resolve_unit(f.get("Unit", ""), self._german),
            unit_token=(f.get("Unit", "") or "").strip(),
            lower=f.get("LowerBorder", "") or "",
            upper=f.get("UpperBorder", "") or "",
            stepping=f.get("Stepping", "") or "",
        )

    def _mk_event(self, eid: str, f: dict) -> Event:
        token = f.get("Address", "") or ""
        acc = self._access.get(token, {})

        def pick(acc_key: str, dp_key: str) -> int | None:
            v = acc.get(acc_key)
            if v is None or v == "":
                v = f.get(dp_key)
            return _intval(v)

        def pick_str(acc_key: str, dp_key: str) -> str:
            """DPDefinitions first (fixture exports), else the access layer,
            which is where the current export keeps the borders."""
            v = f.get(dp_key, "") or ""
            if v == "":
                v = acc.get(acc_key) or ""
            return v

        raw_name = f.get("Name", "") or ""
        # Explicit None checks: 0x0000 is a valid Optolink address, and a
        # falsy-zero `or` chain would treat it as absent.
        addr = _hexaddr(acc.get("address"))
        if addr is None:
            addr = _address_from_token(token)
        if addr is None:
            addr = _address_from_name(raw_name)

        conversion = f.get("Conversion") or acc.get("conversion") or ""

        # value = raw * factor + offset. The export writes the placeholder pair
        # -0.1067 / 6992.58 on rows without a real transform, and
        # ConversionFactor 0 is its "no scaling" sentinel (common on
        # NoConversion rows) -- a literal 0x multiplier is never meaningful, so
        # both count as absent. A real 0 offset is fine and handled at the call
        # site.
        #
        # Except on a MultOffset row, where the pair is the transform itself:
        # it is GWG_Timer1Min's (the one MultOffset row in the export carrying
        # it), most likely the row the stale copies on 660 others descend from.
        # Raw 64972 on a GWG_VBEM unit (issue #35) is 64972 * -0.1067 + 6992.58
        # = 60.07, against that row's 0..60 border; dropped, the catalog
        # shipped the raw counter as seconds.
        def _fval(acc_key: str, dp_key: str, *, is_factor: bool) -> float | None:
            s = f.get(dp_key, "") or acc.get(acc_key) or ""
            if s in _FACTOR_PLACEHOLDERS and conversion != "MultOffset":
                return None
            try:
                v = float(s)
            except (TypeError, ValueError):
                return None
            if is_factor and v == 0.0:
                return None
            return v

        values = [self._values[vid] for vid in self._vlinks.get(eid, ()) if vid in self._values]

        event = Event(
            id=eid,
            name=_friendly(raw_name, self._text),
            name_de=_friendly(raw_name, self._german),
            address=addr,
            conversion=conversion,
            access_type=_intval(f.get("Type")) or 1,
            block_length=pick("block_length", "BlockLength"),
            byte_length=pick("byte_length", "ByteLength"),
            byte_position=pick("byte_position", "BytePosition"),
            bit_length=pick("bit_length", "BitLength"),
            bit_position=pick("bit_position", "BitPosition"),
            lower=pick_str("lower_border", "LowerBorder"),
            upper=pick_str("upper_border", "UpperBorder"),
            stepping=pick_str("stepping", "Stepping"),
            enum_type=(f.get("EnumType", "") or "").lower() in ("1", "true"),
            unit=_resolve_unit(acc.get("unit", ""), self._german),
            unit_token=(acc.get("unit", "") or "").strip(),
            tech=_tech_id(raw_name, token),
            token=token,
            fc_read=(acc.get("fc_read") or f.get("FCRead") or ""),
            fc_write=(acc.get("fc_write") or f.get("FCWrite") or ""),
            prefix_read=(acc.get("prefix_read") or f.get("PrefixRead") or "").strip(),
            prefix_write=(acc.get("prefix_write") or f.get("PrefixWrite") or "").strip(),
            function_value=str(self._ext.get(("ecnEventType", "FunctionValue"), {}).get(eid, "")).strip(),
            parameter_type=(acc.get("parameter_type") or f.get("Parameter") or "").strip(),
            conv_factor=_fval("conversion_factor", "ConversionFactor", is_factor=True),
            conv_offset=_fval("conversion_offset", "ConversionOffset", is_factor=False),
            block_factor=pick("block_factor", "BlockFactor"),
            mapping_type=pick("mapping_type", "MappingType") or None,
            values=values,
        )
        return fix_row(event)

    def _menu_events_by_dp(self) -> dict:
        """dp_id -> event ids in that device's OWN menu tree, sorted by id.

        Vitosoft attaches datapoints to a device in two places: the direct
        ecnDataPointTypeEventTypeLink table, and the device's menu tree --
        ecnEventTypeGroup rows carrying its DataPointTypeId, with datapoints hung
        on them by ecnEventTypeEventTypeGroupLink. Vitosoft shows a device
        through those menus, and many devices carry datapoints ONLY there (e.g.
        V200CO1x's whole (A0)..(B5) coding block, CU401B_S's compressor hours and
        annual performance factors). The menus are strictly per device: every
        group carries exactly one DataPointTypeId, and its path names that
        device (its own token, a variant of it, or
        ecnsysEventTypeGroup~<token>~...). Same idea as VExtractor's "take a
        controller's datapoints from its own menus too"; no code taken.

        Cached; rebuilt when the number of groups or of linked events changes."""
        sig = (len(self._groups), len(self._glinks))
        if self._menu_cache is None or self._menu_cache_sig != sig:
            by_dp: dict = defaultdict(set)
            for eid, links in self._glinks.items():
                for gid, _order in links:
                    g = self._groups.get(gid)
                    if g is not None and g.get("dp"):
                        by_dp[g["dp"]].add(eid)
            self._menu_cache = {
                dp: sorted(ids, key=lambda e: (len(e), e) if str(e).isdigit() else (0, str(e))) for dp, ids in by_dp.items()
            }
            self._menu_cache_sig = sig
        return self._menu_cache

    def events_for(self, device_token: str) -> list[Event]:
        """The device's datapoints: its direct links, then -- unless
        ``menu_datapoints`` is off -- those it carries only in its own menu
        tree (_menu_events_by_dp), each event once; then the hardware findings
        for the device (use_findings) and the manuals' texts (use_labels). A
        mode command has its state register, where the device has one."""
        events = self._raw_events_for(device_token)
        if not events:
            return events
        if self._findings:
            events = apply_findings(events, device_token, self._findings, self._add_source, self._define)
        if self._labels:
            events = apply_labels(events, device_token, self._labels, self.culture)
        return _with_state_rows(events)

    def fault_texts(self) -> tuple[dict, dict, dict]:
        """(per_device, generic, gfa) fault-code texts from the loaded language:

        * per_device -- token -> {code: text}, ``viessmann.errorcode.<token>.<XX>``
        * generic    -- {code: text}, ``viessmann.errorcode.<XX>`` (Vitotronic)
        * gfa        -- chip -> {code: text}, ``viessmann.errorcode.fa.<chip>.<XX>``;
                        the chip is the byte GFA_Kennung (0x7650) reads, in hex

        The keys are hex code bytes; anything that is not one is skipped. Only
        the full Textresource_<culture>.xml files carry these; with the slim
        Textresource.xml alone all three are empty. Built once per catalog --
        --export-all asks for every device."""
        if self._fault_index is None:
            per_device: dict = defaultdict(dict)
            generic: dict = {}
            gfa: dict = defaultdict(dict)
            prefix = "viessmann.errorcode."
            for label, text in self._text.items():
                if not label.startswith(prefix) or not (text or "").strip():
                    continue
                parts = label[len(prefix) :].split(".")
                try:
                    code = int(parts[-1], 16)
                except ValueError:
                    continue
                if not 0 <= code <= 0xFF:
                    continue
                text = text.strip()
                if len(parts) == 1:
                    generic[code] = text
                elif len(parts) == 2:
                    per_device[parts[0]][code] = text
                elif len(parts) == 3 and parts[0] == "fa":
                    gfa[parts[1].upper()][code] = text
            self._fault_index = (dict(per_device), generic, dict(gfa))
        return self._fault_index

    def rpc_selector_addresses(self) -> frozenset:
        """Addresses the export calls some procedure at with a parameter, over
        every event (transforms._rpc_selector_addresses). Built on first use."""
        if self._rpc_selectors is None:
            self._rpc_selectors = _rpc_selector_addresses(self._events.values())
        return self._rpc_selectors

    def identification_for(self, token: str) -> dict:
        for r in self._ident:
            if r.get("token") == token:
                return r
        return {}

    def resolve_pool(self, device_id: int, hw: int | None, sw: int):
        """See identify.resolve_pool."""
        return resolve_pool(self._ident, device_id, hw, sw)

    def resolve(self, device_id: int, hw: int, sw: int, f0: int | None = None):
        """See identify.resolve_device."""
        return resolve_device(self._ident, device_id, hw, sw, f0)


def load_catalog(data_dir: str, culture: str = "de") -> Catalog:
    """Load the Vitosoft export under *data_dir* (streams DPDefinitions)."""
    dp_path = _find_dpdefinitions(data_dir)
    if not dp_path:
        raise SystemExit(
            f"no DPDefinitions*.xml found under {data_dir!r}. "
            "Point --data at the Vitosoft export directory (unzip DPDefinitions.zip first)."
        )
    access = _load_access(_find_file(data_dir, "ecnEventType.xml"))
    ident = _load_identification(_find_file(data_dir, "ecnDataPointType.xml"))
    textmap, german = _load_text_layers(data_dir, culture)
    if not access:
        print(
            "warning: ecnEventType.xml not found next to DPDefinitions.xml; "
            "lengths/bit masks/addresses may be incomplete (the 2026 export keeps "
            "them there, not in DPDefinitions.xml).",
            file=sys.stderr,
        )

    types: dict = {}
    dp_name: dict = {}
    links: dict = defaultdict(list)
    vlinks: dict = defaultdict(list)
    raw_events: dict = {}
    raw_values: dict = {}
    groups: dict = {}
    glinks: dict = defaultdict(list)
    rule_groups: dict = {}
    rule_conditions: dict = defaultdict(list)
    # ecnTableExtensionValue comes before the ecnTableExtension rows that say
    # which field a RefId is, so the raw values are kept until the end; the
    # Base64 strings repeat a lot and are shared.
    ext_fields: dict = {}  # RefId -> (TableName, FieldName)
    ext_raw: dict = defaultdict(dict)  # RefId -> {row Id: Base64}
    shared: dict = {}

    context = ET.iterparse(dp_path, events=("start", "end"))
    _, root = next(context)

    for event, el in context:
        if event != "end":
            continue
        ln = _local(el.tag)
        if ln in _WANTED_ROWS:
            f = {_local(c.tag): (c.text or "").strip() for c in el}
            if ln == "ecnDatapointType":
                dp_id = f.get("Id")
                if dp_id:
                    token = f.get("Address") or f.get("Name") or dp_id
                    types[token] = dp_id
                    dp_name[dp_id] = f.get("Name") or token
            elif ln == "ecnDataPointTypeEventTypeLink":
                d, e = f.get("DataPointTypeId"), f.get("EventTypeId")
                if d and e:
                    links[d].append(e)
            elif ln == "ecnEventType":
                if f.get("Id"):
                    raw_events[f["Id"]] = f
            elif ln == "ecnEventTypeEventValueTypeLink":
                e = f.get("EventTypeId")
                v = f.get("EventValueId") or f.get("EventValueTypeId")  # real field is EventValueId
                if e and v:
                    vlinks[e].append(v)
            elif ln == "ecnEventValueType":
                if f.get("Id"):
                    raw_values[f["Id"]] = f
            elif ln == "ecnEventTypeGroup":
                gid = f.get("Id")
                if gid:
                    groups[gid] = {
                        "path": f.get("Address") or "",  # readable "TOKEN~10_Bedienung~..."
                        "name": f.get("Name") or "",
                        "dp": f.get("DataPointTypeId") or "",
                        "order": _intval(f.get("OrderIndex")) or 0,
                        "parent": f.get("ParentId") or "",
                    }
            elif ln == "ecnEventTypeEventTypeGroupLink":
                e, gid = f.get("EventTypeId"), f.get("EventTypeGroupId")
                if e and gid:
                    glinks[e].append((gid, _intval(f.get("EventTypeOrder")) or 0))
            elif ln == "ecnDisplayConditionGroup":
                if f.get("Id"):
                    # -1 stands for "none" in the Id columns.
                    rule_groups[f["Id"]] = {
                        "kind": _intval(f.get("Type")) or 0,  # 1 AND, 2 OR
                        "parent": _id_or_none(f.get("ParentId")),
                        "group": _id_or_none(f.get("EventTypeGroupIdDest")),
                        "event": _id_or_none(f.get("EventTypeIdDest")),
                    }
            elif ln == "ecnDisplayCondition":
                rid = f.get("ConditionGroupId")
                if rid:
                    rule_conditions[rid].append(
                        {
                            "event": f.get("EventTypeIdCondition") or "",
                            "value": f.get("EventTypeValueCondition") or "",
                            "op": _intval(f.get("Condition")),  # 0 ==, 1 !=, 2 >, 4 <
                        }
                    )
            elif ln == "ecnTableExtension":
                if f.get("Id"):
                    # Older fields are named "label.tableextension.<table>.<field>"
                    # (Option, FCRead, Identification), newer ones bare
                    # (FunctionValue, LogicalGroupMapping).
                    table = f.get("TableName") or ""
                    field = (f.get("FieldName") or "").removeprefix(f"label.tableextension.{table}.")
                    ext_fields[f["Id"]] = (table, field)
            elif ln == "ecnTableExtensionValue":
                ref, value = f.get("RefId"), f.get("InternalValue")
                row_id = (f.get("PkValue") or "").split(";", 1)[0]  # "Id;CompanyId"
                if ref and row_id and value:
                    ext_raw[ref][row_id] = shared.setdefault(value, value)
        if ln.startswith(_CONTAINER_PREFIXES):
            # Free the finished row / dataset, and drop finished children from
            # the root so it does not grow with the file.
            el.clear()
            if len(root) > 1000:
                del root[:-1]

    ext: dict = {}
    for ref, key in ext_fields.items():
        if key in _WANTED_EXTENSIONS:
            decoded = {row_id: _decode_ext_value(v) for row_id, v in ext_raw.get(ref, {}).items()}
            ext[key] = {row_id: v for row_id, v in decoded.items() if v not in (None, "")}

    return Catalog(
        types,
        dp_name,
        links,
        raw_events,
        vlinks,
        raw_values,
        access,
        ident,
        textmap,
        groups=groups,
        glinks=glinks,
        german=german,
        culture=culture,
        ext=ext,
        rules={"groups": rule_groups, "conditions": dict(rule_conditions)},
    )
