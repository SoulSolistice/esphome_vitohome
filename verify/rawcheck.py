"""Every shipped catalog entity against the raw Vitosoft rows of its device.

Independent of scripts/: raw rows come from rawload.py, the meaning of an entity
from docs/converters.md, the meaning of a row from the export's own columns.
The two readings of a block are compared on every single bit of either field, which
settles it: both only pick bits. Every kind of entity has its check: single datapoints, the days of a weekly program, the
records of a fault history, and entities made of others (climate, water heater,
a value in several cells).

  python rawcheck.py <raw.pkl> <catalogs dir> [--lang en] [--only token] [--json out]
"""

import collections
import difflib
import glob
import json
import multiprocessing
import os
import pickle
import random
import re
import sys

import yaml


class L(yaml.CSafeLoader):
    pass


L.add_multi_constructor(
    "!", lambda ld, suf, node: ("!" + suf, ld.construct_scalar(node) if isinstance(node, yaml.ScalarNode) else None)
)

args = sys.argv[1:]


def opt(name, default=None):
    if name in args:
        i = args.index(name)
        v = args[i + 1]
        del args[i : i + 2]
        return v
    return default


LANG = opt("--lang", "en")
ONLY = opt("--only")
JSON = opt("--json")
with open(args[0], "rb") as _f:
    raw = pickle.load(_f)
CAT = os.path.join(args[1], LANG)

ev_by_id = {r["Id"]: r for r in raw["ecnEventType"]}
acc = raw["access"]
dp_of = {r["Address"]: r["Id"] for r in raw["ecnDatapointType"]}
direct = collections.defaultdict(list)
for r in raw["ecnDataPointTypeEventTypeLink"]:
    direct[r["DataPointTypeId"]].append(r["EventTypeId"])
grp = {r["Id"]: r for r in raw["ecnEventTypeGroup"]}
menu = collections.defaultdict(set)
for r in raw["ecnEventTypeEventTypeGroupLink"]:
    g = grp.get(r["EventTypeGroupId"])
    if g and g.get("DataPointTypeId"):
        menu[g["DataPointTypeId"]].add(r["EventTypeId"])
vals = {r["Id"]: r for r in raw["ecnEventValueType"]}
vlinks = collections.defaultdict(list)
for r in raw["ecnEventTypeEventValueTypeLink"]:
    vlinks[r["EventTypeId"]].append(r.get("EventValueId") or r.get("EventValueTypeId"))
TXT = {k: v[1] for k, v in raw["text_" + LANG].items()}
TXTDE = {k: v[1] for k, v in raw["text_de"].items()}

SCALE = {
    "Div2": 0.5,
    "Div10": 0.1,
    "Div100": 0.01,
    "Div1000": 0.001,
    "Mult2": 2,
    "Mult5": 5,
    "Mult10": 10,
    "Mult100": 100,
    "Sec2Hour": 1 / 3600,
    "Sec2Minute": 1 / 60,
    "NoConversion": 1,
    "": 1,
    "RotateBytes": 1,
}
CONV = {
    "noconv": 1,
    "div2": 0.5,
    "div10": 0.1,
    "div100": 0.01,
    "div1000": 0.001,
    "sec2hour": 1 / 3600,
    "mult2": 2,
    "mult5": 5,
    "mult10": 10,
    "mult100": 100,
    "rotatebytes": 1,
}
PLACE = {"-0.1067", "6992.58"}


def num(s, d=None):
    try:
        return float(s)
    except (TypeError, ValueError):
        return d


def ival(s, d=0):
    try:
        return int(s)
    except (TypeError, ValueError):
        return d


class Row:
    """One datapoint as the two raw tables describe it."""

    def __init__(self, e):
        self.e = e
        a = self.a = acc.get(e["Address"], {})
        self.id = e["Id"]
        self.token = e["Address"]
        self.stem = self.token.split("~", 1)[0]
        addr = a.get("Address") or (self.token.split("~", 1)[1] if "~" in self.token else "")
        try:
            self.addr = int(addr, 16)
        except ValueError:
            self.addr = None
        self.block, self.bytes_, self.pos = (
            ival(a.get("BlockLength")),
            ival(a.get("ByteLength")),
            ival(a.get("BytePosition")),
        )
        self.bitlen, self.bitpos = ival(a.get("BitLength")), ival(a.get("BitPosition"))
        self.conv = e.get("Conversion") or a.get("Conversion") or ""
        self.conv2 = a.get("Conversion") or ""
        self.factor, self.offset = a.get("ConversionFactor", ""), a.get("ConversionOffset", "")
        self.param = a.get("Parameter", "")
        self.fcr, self.fcw = a.get("FCRead", ""), a.get("FCWrite", "")
        self.type = ival(e.get("Type"), 1)
        self.mode = a.get("AccessMode", "")
        self.lower, self.upper, self.step = a.get("LowerBorder", ""), a.get("UpperBorder", ""), a.get("Stepping", "")
        self.unit = a.get("Unit", "")
        self.blockfactor = ival(a.get("BlockFactor"))
        self.mapping = ival(a.get("MappingType"))
        self.options = []
        for v in vlinks.get(self.id, ()):
            r = vals.get(v)
            if r is None:
                continue
            n = r.get("EnumAddressValue", "")
            if n != "":
                self.options.append((int(float(n)), r))
            for k, attr in (("LowerBorder", "lower"), ("UpperBorder", "upper"), ("Stepping", "step"), ("Unit", "unit")):
                if not getattr(self, attr) and r.get(k):
                    setattr(self, attr, r[k])

    def signed(self):
        return self.param[:1] == "S" and self.param != "String"

    def big(self):
        return "HighByteFirst" in self.param or self.conv == "RotateBytes"

    def decode(self, b):
        """(raw integer, value) by the row's own columns; None when no number."""
        if self.bitlen:
            whole = int.from_bytes(b, "big")
            total = 8 * len(b)
            if self.bitpos + self.bitlen > total:
                return None
            n = (whole >> (total - self.bitpos - self.bitlen)) & ((1 << self.bitlen) - 1)
        else:
            w = self.bytes_ or self.block or 1
            f = b[self.pos : self.pos + w]
            if len(f) < w:
                return None
            n = int.from_bytes(f, "big" if self.big() else "little", signed=False)
        return n, w if not self.bitlen else 0

    def scale(self):
        """(factor, offset, kind)."""
        if self.conv == "MultOffset":
            f, o = num(self.factor, 0.0), num(self.offset, 0.0)
            return (f or 1.0), o, "declared"
        if self.conv in SCALE:
            f = num(self.factor, 0.0)
            if self.conv in ("", "NoConversion") and f and self.factor not in PLACE:
                return 1.0, 0.0, "noconv+factor"
            return SCALE[self.conv], 0.0, "declared"
        return None


def ent_field(ent):
    """The integer an entity extracts, as docs/converters.md states it."""
    L_ = int(ent.get("length", 1))
    off = ent.get("byte_offset")
    w = int(ent.get("byte_length", 1)) if off is not None else L_
    off = int(off or 0)

    def f(b):
        fld = b[off : off + w]
        m = ent.get("bit_mask")
        if m is not None:
            m = int(m)
            low = (m & -m).bit_length() - 1
            return ((fld[0] if ent["_platform"] != "binary_sensor" else b[off]) & m) >> low, 0
        return int.from_bytes(fld, "big" if ent.get("converter") == "rotatebytes" else "little"), w

    return f


def payloads(size, r, off, width):
    """Blocks of *size* bytes that tell the row's field from the entity's bytes
    [off, off + width): none, each bit of either, all bits around them, all."""
    if r.bitlen:
        first, last = r.bitpos // 8, (r.bitpos + r.bitlen - 1) // 8
    else:
        first, last = r.pos, r.pos + (r.bytes_ or r.block or 1) - 1
    fields = sorted({*range(first, last + 1), *range(off, off + width)} & set(range(size)))
    yield bytes(size)
    for i in fields:
        for bit in range(8):
            yield bytes(1 << bit if n == i else 0 for n in range(size))
    yield bytes(0 if n in fields else 0xFF for n in range(size))
    yield b"\xff" * size


def field_text(ent):
    """The bytes and bits an entity takes, as its catalog block says."""
    keys = ("length", "byte_offset", "byte_length", "bit_mask", "converter")
    return " ".join(f"{k}={ent[k]}" for k in keys if k in ent)


def signed_of(n, w):
    return n - (1 << (8 * w)) if w and n >> (8 * w - 1) else n


def ent_value(ent, n, w):
    c = ent.get("converter", "noconv")
    s = ent.get("signed")
    if s is None:
        s = c in ("div2", "div10")
    if s and ent.get("bit_mask") is None:
        n = signed_of(n, w)
    v = n * (float(ent["scale"]) if "scale" in ent else CONV[c]) + float(ent.get("value_offset", 0))
    for flt in ent.get("filters") or []:
        ((k, x),) = flt.items()
        if k == "multiply":
            v *= float(x)
        elif k == "offset":
            v += float(x)
    return v, s


SPLIT = re.compile(r"^  - platform: ")


def entities(path):
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")
    m = next(re.search(r"device: (\S+)", ln) for ln in lines[:4] if "generated for device" in ln)
    section, pend, out, cur = None, [], [], None
    comments = []
    for ln in lines:
        if re.match(r"^[a-z_]+:$", ln):
            section, pend, cur = ln[:-1], [], None
        elif ln.startswith("# --- datapoints needing custom decode"):
            section, cur = "comments", None
        elif section == "comments":
            comments.append(ln)
        elif SPLIT.match(ln):
            cur = {"section": section, "notes": pend, "body": [ln]}
            pend = []
            out.append(cur)
        elif re.match(r"^\s{0,4}#", ln) and (cur is None or not ln.startswith("    ")):
            pend.append(ln.strip())
            cur = None
        elif ln.strip() == "":
            cur = None if section is None else cur
            if cur is not None:
                cur = None
        elif cur is not None:
            cur["body"].append(ln)
    doc = yaml.load("\n".join(x for x in lines), Loader=L)
    flat = {}
    for sec, items in doc.items():
        for it in items or []:
            if isinstance(it, dict):
                it["_platform"] = sec
                flat[it.get("id")] = it
    for x in out:
        mid = next((re.match(r"\s+id: (\S+)", b).group(1) for b in x["body"] if re.match(r"\s+id: (\S+)", b)), None)
        if mid in flat:
            flat[mid]["_notes"] = x["notes"]
            flat[mid]["_body"] = "\n".join(x["body"])
    split_names(flat)
    return m.group(1), flat, comments, "\n".join(lines)


# A name of the firmware around a catalog, which one of a device repeats.
FIRMWARE = ("text_sensor", "device_identification")


def slug(name):
    """A name as ESPHome compares it."""
    return re.sub(r"[^0-9a-z-]", "_", name.lower())


def split_names(flat):
    """A name that repeats on its platform says behind it what sets the entity
    apart, "Level (RF subscriber 1)": the two parts, in _name and _apart."""
    ends = {i: re.fullmatch(r"(.+) \(([^()]+)\)", str(ent.get("name", ""))) for i, ent in flat.items()}
    shared = collections.Counter()
    for i, ent in flat.items():
        for name in {str(ent.get("name", "")), ends[i].group(1) if ends[i] else ""} - {""}:
            shared[ent["_platform"], slug(name)] += 1
    shared[FIRMWARE] += 1
    for i, ent in flat.items():
        ent["_name"], ent["_apart"] = str(ent.get("name", "")), ""
        if ends[i] and shared[ent["_platform"], slug(ends[i].group(1))] > 1:
            ent["_name"], ent["_apart"] = ends[i].groups()


def san(s):
    s = re.sub(r"_+", "_", re.sub(r"[^0-9A-Za-z_]", "_", s)).strip("_")
    return "id_" + s if not s or s[0].isdigit() else s


ACCESS = {
    "physical_read": "physical",
    "virtual_read": "virtual",
    "eeprom_read": "eeprom",
    "xram_read": "xram",
    "port_read": "port",
    "be_read": "be",
    "kmbus_eeprom_read": "kmbus_eeprom",
}
found = collections.defaultdict(list)
stats = collections.Counter()


def rep(cls, tok, ent, msg):
    found[cls].append((tok, ent.get("id") if isinstance(ent, dict) else ent, msg))


# Vitosoft's unit tokens, less "ecnUnit.", and the symbol of each.
UNITS = {
    "K Sec": "K·s", "l pro min": "L/min", "Liter": "L", "Tonnen": "t", "kg_pro_h": "kg/h", "g_pro_sec": "g/s", "VAr": "var",
    "kWh pro m3": "kWh/m³", "ct_pro_kwh": "ct/kWh", "kW_10": "1/10 kW", "sech": "s/h", "rps pro s": "rps/s", "Pts": "pts", "Pkt": "pts",
    "Grad C": "°C", "K": "K", "Prozent": "%", "Stunden": "h", "h": "h", "Minuten": "min", "Sekunden": "s", "Sek.": "s",
    "Tage": "d", "Monate": "months", "kW": "kW", "KW": "kW", "W": "W", "VA": "VA", "var": "var", "kWh": "kWh", "Wh": "Wh",
    "MWh": "MWh", "Bar": "bar", "mBar": "mbar", "Bar (absolut)": "bar", "V": "V", "Volt": "V", "A": "A", "Hz": "Hz",
    "U pro min": "rpm", "l pro h": "L/h", "m3 pro h": "m³/h", "cbm pro h": "m³/h", "m3": "m³", "K Min": "K·min",
    "K pro h": "K/h", "Prozent pro K": "%/K", "dBm": "dBm", "ppm": "ppm", "Grad C pro Min": "°C/min",
}  # fmt: skip
YES = re.compile(r"(\d+ *[:=-]? *)*(ja|yes|ein|on|aktiv|vorhanden|freigegeben|mit\b.*|enabled?|true)", re.IGNORECASE)
NO = re.compile(
    r"(\d+ *[:=-]? *)*(nein|no|aus|off|inaktiv|nicht\b.*|gesperrt|ohne\b.*|kein\b.*|disabled?|false)", re.IGNORECASE
)
OFF_MODES = re.compile(r"abschalt|standby|nur (warm)?w|dauernd aus", re.IGNORECASE)
RESETS = re.compile(
    r"lösch|loesch|delet|\breset|rücksetz|grundeinstellung|anlieferzustand|factory|Loesch|Clear", re.IGNORECASE
)


def unquoted(s):
    """A text without the quoting of the CSV file some English ones come from."""
    if re.fullmatch(r'"([^"]|"")*"', s, re.DOTALL) and len(s) > 1:
        return s[1:-1].replace('""', '"')
    return s[:-1] if s.endswith('"') and s.count('"') == 1 else s


def norm(s):
    """A text as an entity can carry it: ESPHome allows no slash in a name."""
    return re.sub(r"\s+", " ", s or "").strip().replace("/", "⁄")


def lookup(key, texts):
    """A Vitosoft text by its @@ key; event value keys come with and without .name."""
    key = (key or "").removeprefix("@@")
    found_ = next((t for k in (key, key.replace(".name.", ".", 1)) if (t := texts.get(k, "")).strip()), "")
    return unquoted(found_).strip()


def option_texts(v):
    """An option's (Description, German UI text, UI text of this language)."""
    names = (v.get("Name"), v.get("EnumReplaceValue"))
    german, own = (next((t for n in names if (t := lookup(n, texts))), "") for texts in (TXTDE, TXT))
    return (v.get("Description") or "").strip(), german, own


def plain(text, value):
    """An option text without its value and punctuation, for comparing two."""
    text = re.sub(r" \(0x[0-9A-F]+\)$", "", str(text))
    return re.sub(r"[\W_]+", "", re.sub(rf"^\s*{value}(?!\d)\s*[:=-]*", "", text)).lower()


def code_word(s):
    """A name out of the controller's software, "TEMP_OKAY", or a text key."""
    return s.startswith("@@") or bool(re.fullmatch(r"[^\s_]+(_[^\s_]+)+", s))


def label_ok(lbl, val, v):
    """Whether a shipped option label is what Vitosoft says in this language:
    the UI text; in German, or where the language has none, the Description too,
    unless that is a code word and there is a text."""
    description, german, own = option_texts(v)
    if re.search(r"@@|\S~\d+$", str(lbl)):
        return False
    if code_word(description) and german:
        description = ""
    cand = {own} if LANG != "de" and own else {description, german}
    cand = {plain(c, val) for c in cand if c}
    return not cand or plain(lbl, val) in cand


def contradict(description, german, value):
    """Whether an option's two German texts say different things."""
    if any(a.fullmatch(description) and b.fullmatch(german) for a, b in ((YES, NO), (NO, YES))):
        return True
    a, b = plain(description, value), plain(german, value)
    return min(len(a), len(b)) > 2 and difflib.SequenceMatcher(None, a, b).ratio() < 0.45


NAMED_CIRCUIT = re.compile(r"A1M1|\bA1\b|\b(?:HK|HC|[Hh]eating [Cc]ircuit|Heizkreis) ?([1-4])\b|\bM([1-4])(?![0-9A-Za-z])")
COMPRESSOR = re.compile(r"(?i)(?:verdichter|compressor)[ _]?([1-9])(?!\d)")
CODING = re.compile(r"^\((P?[0-9A-F]{2,4})\)")


def misnamed(name, r):
    """What a name says that its datapoint is not: another heating circuit,
    another compressor, another coding than Vitosoft's German text. Vitosoft
    has such names itself; labels.toml corrects them."""
    circuits = {int(m.group(1) or m.group(2) or 1) for m in NAMED_CIRCUIT.finditer(name)}
    if not circuits and NAMED_CIRCUIT.search(norm(lookup(r.e.get("Name"), TXTDE))):
        yield "NAME without its heating circuit"
    if circuit(r.stem) and circuits and circuit(r.stem) not in circuits:
        yield "NAME of another heating circuit"
    own, said = COMPRESSOR.search(r.stem), COMPRESSOR.findall(name)
    if own and said and own.group(1) not in said:
        yield "NAME of another compressor"
    german, code = CODING.match(norm(lookup(r.e.get("Name"), TXTDE))), CODING.match(name)
    if german and code and german.group(1) != code.group(1):
        yield "NAME with another coding"


def check_text(tok, ent, r):
    """Name, unit, option texts and what a flag's or a switch's two states mean."""
    p = []
    notes = " ".join(ent.get("_notes", []))
    plat = ent["_platform"]
    want = norm(lookup(r.e.get("Name"), TXT) or lookup(r.e.get("Name"), TXTDE))
    # Without a text its key is the name.
    want = want or norm((r.e.get("Name") or r.stem).rpartition("eventtype.name.")[2].removeprefix("@@").replace("_", " "))
    # Vitosoft has names that end in brackets itself, "Sensor status, CTS (5A)".
    if norm(str(ent.get("name", ""))) == want:
        ent["_name"], ent["_apart"] = want, ""
    # One coding under two numberings carries both.
    name = name_of(ent)
    coding = re.compile(r"^\(([0-9A-Fa-f]{2,3})(⁄[0-9A-Fa-f]{2,3})?\) *")
    # A key of words: "BatteryEnergyStorageSystem.Battery.StateOfCharge".
    if (
        want.startswith("BatteryEnergyStorageSystem.")
        and want.partition(".")[2].replace(".", "").lower() == name.replace(" ", "").lower()
    ):
        name = want
    # "BURNER" is "Burner" in the catalog.
    if want.isupper() and name.upper() == want:
        name = want
    if want and name != want and coding.sub("", name) != coding.sub("", want):
        p.append(("NAME is not Vitosoft's", f"{name} | Vitosoft {want}"))
    p += [(kind, name) for kind in misnamed(name, r)]
    unit = ent.get("unit_of_measurement") or ""
    raw_unit = r.unit.removeprefix("ecnUnit.")
    if ent.get("converter") == "sec2hour" and unit != "h":
        p.append(("HOURS under another unit", unit or "none"))
    if plat in ("sensor", "number") and unit != UNITS.get(raw_unit, raw_unit):
        p.append(("UNIT differs", f"{unit or 'none'} | raw {r.unit or 'none'}"))
    texts = {v: option_texts(rr) for v, rr in reversed(r.options)}
    repeated = collections.Counter(d for d, _g, _o in texts.values())
    if "options" in ent or plat == "switch":
        for v, (description, german, _own) in sorted(texts.items()):
            if repeated[description] == 1 and contradict(description, german, v):
                kind = "WRITABLE option" if plat in ("select", "switch") else "OPTION"
                p.append((f"{kind} has two texts in the raw data", f"value {v}: {description!r} and {german!r}"))
    if plat == "switch":
        on, off = (int(ent.get(k, d)) for k, d in (("on_value", 1), ("off_value", 0)))
        says = [next((t for t in reversed(texts.get(v, ("", "", ""))[:2]) if t), "") for v in (on, off)]
        if texts and not (YES.fullmatch(says[0]) and NO.fullmatch(says[1])):
            p.append(("SWITCH states are not named yes and no", f"on {on}: {says[0]!r}, off {off}: {says[1]!r}"))
        if not texts and (on, off) != (1, 0):
            p.append(("SWITCH values without raw options", f"{on}/{off}"))
    if plat == "binary_sensor" and "filters" in ent:
        p.append(("FILTER on a flag", str(ent["filters"])))
    # What the catalog says beside a flag or a switch: "# on = ..; off = ..",
    # "# on 0x01 = ..; off 0x00 = ..", or a comment at each value.
    body = ent.get("_body", "")
    states = re.search(r"(?m)# on(?: \S+)? = (.*); off(?: \S+)? = (.*?)(?: \(field values\))?$", body)
    labels = states.groups() if states else re.findall(r"(?m)^    o(?:n|ff)_value: \S+  # (.*)$", body)
    if len(labels) == 2:
        for v, label in zip((int(ent.get("on_value", 1)), int(ent.get("off_value", 0))), labels, strict=True):
            if v in texts and not label_ok(label, v, next(rr for vv, rr in r.options if vv == v)):
                p.append(("OPTION label differs", f"value {v}"))
    if ent.get("status_offset") is not None and "status_offset" not in notes:
        at = r.pos + (r.bytes_ or 0)
        if ent["status_offset"] != at or r.block <= at:
            p.append(("STATUS byte is not the one behind the value", f"{ent['status_offset']} | raw {at} of {r.block}"))
    return p


def check_filters(ent, r):
    """The filters besides scale and offset: one that shows a value no raw row
    allows as unknown, which must keep the row's own range."""
    p = []
    for flt in ent.get("filters") or []:
        ((kind, x),) = flt.items()
        if kind in ("multiply", "offset"):
            continue
        m = re.fullmatch(r"return x ([<>]) (-?[\d.]+)f \? NAN : x;", str(x)) if kind == "lambda" else None
        if not m:
            p.append(("FILTER of an unknown kind", f"{kind}: {x}"))
            continue
        limit = float(m.group(2))
        borders = [b for b in (num(r.lower), num(r.upper)) if b is not None]
        if any(b < limit if m.group(1) == "<" else b > limit for b in borders):
            p.append(("FILTER hides a value of the raw range", f"{x} | raw {r.lower}..{r.upper}"))
    return p


def check_codes(tok, ent):
    """A fault history's texts, all of them, against the text files."""
    codes = {int(k): str(v) for k, v in (ent.get("codes") or {}).items()}
    if not codes:
        return
    for prefix in (f"viessmann.errorcode.{tok}.", "viessmann.errorcode."):
        want = {}
        for texts in (TXTDE, TXT):
            for k, v in texts.items():
                if k.startswith(prefix) and re.fullmatch(r"[0-9A-Fa-f]{1,2}", k[len(prefix) :]) and v.strip():
                    want[int(k[len(prefix) :], 16)] = v.strip()
        if want:
            break
    stats["fault texts"] += len(codes)
    if codes != want:
        rep("FAULT TEXTS differ from the text file", tok, ent, f"{len(set(codes.items()) ^ set(want.items()))} texts")


def check_button(tok, ent, r):
    """A procedure an entity calls: its parameter, and that it deletes nothing."""
    p = [] if ent.get("type") == "action" else [("PROCEDURE without type action", str(ent.get("type")))]
    want = (r.a.get("PrefixWrite") or "").removeprefix("0x").replace(" ", "")
    have = bytes(int(x) for x in ent.get("prefix", []))
    if have != bytes.fromhex(want):
        p.append(("PROCEDURE parameter differs", f"{have.hex() or 'none'} | raw {want or 'none'}"))
    if any(RESETS.search(t) for t in (r.stem, lookup(r.e.get("Name"), TXTDE), str(ent.get("name")))):
        p.append(("PROCEDURE that resets or deletes", r.stem))
    return p


DAYS = ("mo", "di", "mi", "do", "fr", "sa", "so")


# The names the generator makes up, per language: a fault history's slots, and
# what has no row of its own. Vitosoft's names are never among them.
OWN_NAMES = {
    "de": {
        "days": ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"),
        "fault": "Fehler", "newest": "Letzter Fehler", "circuit": "Heizkreis", "dhw": "Warmwasser",
        "burner": "Brennerstunden", "device": "Geraete-Typ",
    },
    "en": {
        "days": ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"),
        "fault": "Fault", "newest": "Last fault", "circuit": "Heating circuit", "dhw": "Domestic hot water",
        "burner": "Burner hours", "device": "Device type",
    },
}[LANG]  # fmt: skip


def name_of(ent):
    """The entity's name, without what sets a repeated one apart."""
    return norm(ent["_name"])


# Words behind a repeated name, and what the technical id has for each.
APART = {
    r"(?i)gas\b|gasverbrauch|gas consumption": r"(?i)gas",
    r"Öl|\boil": r"_Oel",
    r"Sommer|summer": r"sommer|^verzoeg_mod_ein$",
    r"Winter|winter": r"winter",
    r"dies(es|er) |this ": r"(?i)_akt_",
    r"Vor(jahr|monat)$|last ": r"(?i)_vor",
    r"Betriebsstunden|hours run": r"Laufzeiten|_05BC_",
    r"Schaltzyklen|switching cycles": r"Zyklen|_053C$",
    r"bezogen|purchased": r"_Kauf_",
    r"verkauft|sold": r"_Verkauf_",
    r"erzeugte Wärme|heat generated": r"_heat_gen_",
    r"erzeugter Strom|electricity generated": r"_EEE_",
    r"CO2": r"_CO2_",
    r"LON": r"^nvo",
    r"gefiltert|filtered": r"Tiefpass",
    r"^Programm": r"Betriebsart|_BA_",
    r"^programme": r"Betriebsart|_BA_",
    r"Heizen oder|heating or": r"Betriebsmodus|_BM_",
    r" (ein|on)$": r"_ein$",
    r" (aus|off)$": r"_aus$",
    r" (auf|open)$": r"(?i)auf$",
    r" (zu|close)$": r"(?i)zu$",
}


def check_apart(tok, ent):
    """What sets a repeated name apart holds for the entity: its address, its
    heating circuit (their blocks are at 0x2xxx, 0x3xxx, 0x4xxx and 0x8xxx), the
    numbers and words of its technical id."""
    eid, address = str(ent["id"]), int(ent.get("address", 0))
    for part in ent["_apart"].split(", ") if ent["_apart"] else ():
        if m := re.fullmatch(r"(?:Adresse|address) (0x[0-9A-F]{4})", part):
            good = int(m.group(1), 16) == address
        elif m := re.fullmatch(r"(?:Byte|byte) (\d+)", part):
            good = int(m.group(1)) == ent.get("byte_offset", 0)
        elif m := re.fullmatch(r"H[KC]([1-4])", part):
            block = {2: 1, 3: 2, 4: 3, 8: 4}.get(address >> 12)
            good = int(m.group(1)) == (block or int(re.search(r"(?:HK|M)(\d)", eid).group(1)))
        else:
            numbers = re.findall(r"\d+", part.replace("CO2", ""))
            if re.search(r"Verdichter|compressor", part):  # 0x50xx and 0x51xx
                good = numbers == [str((address >> 8 & 15) + 1)]
            else:
                good = all(n in re.findall(r"\d+", eid) for n in numbers)
            good = good and all(re.search(has, eid) for says, has in APART.items() if re.search(says, part))
        if not good:
            rep("NAME set apart by what does not hold", tok, ent, f"{ent.get('name')} at {address:#06x}")
    stats["names set apart"] += bool(ent["_apart"])


def check_day_name(tok, ent, r, day):
    """A program's name is Vitosoft's and the day; German has a form of its own
    for the Vitotronic's, from the token."""
    want = lookup(r.e.get("Name"), TXT) or lookup(r.e.get("Name"), TXTDE) or r.stem.replace("_", " ")
    if LANG == "de" and r.stem.startswith("Schaltzeiten_"):
        want = "Schaltzeit " + r.stem.removeprefix("Schaltzeiten_").replace("_", " ")
    for kind in misnamed(name_of(ent), r):
        rep(kind, tok, ent, str(ent.get("name")))
    if name_of(ent) != norm(f"{want} {OWN_NAMES['days'][day]}"):
        rep("NAME of a program day is another", tok, ent, f"{ent.get('name')} | raw {want}, day {day + 1}")


def slot_name_ok(ent, r, slot):
    """A fault slot's name has the slot's own number, and what is before or
    behind it is of the row's token."""
    m = re.fullmatch(rf"(?:(.+?) )?(?:{OWN_NAMES['newest']}|{OWN_NAMES['fault']} (\d\d))(?: \((.+)\))?", name_of(ent))
    own = None if r.blockfactor else re.search(r"\d+$", r.stem)
    number = int(own.group()) if own else slot
    before = (m.group(1) or "").replace("Fault history", "Fehlerhistorie").replace("Fault log", "Fehlerhist") if m else ""
    words = {w.lower() for w in re.findall(r"\w+", f"{before} {(m and m.group(3)) or ''}")}
    known = re.sub(r"[\W_]+", " ", r.stem + " " + r.token).lower()
    return m is not None and int(m.group(2) or 1) == number and all(w in known or w == "gfa" for w in words)


def check_own_name(tok, ent, want):
    if name_of(ent) != want:
        rep("NAME is not the one of its kind", tok, ent, f"{ent.get('name')} | {want}")


def check_day(tok, ent, rows, writable):
    """One day of a weekly program: an eighth-byte step of a boiler program
    (MappingType 1, seven records of 8 bytes, written whole) or a day's 24 bytes
    of a heat pump's, addressed per record (docs/design_notes.md 8m)."""
    addr, eid = int(ent["address"]), str(ent["id"])
    stem, _, day = eid.rpartition("_")
    for r in rows:
        if r.addr is None or not r.blockfactor or r.mapping not in ((1,) if writable else (2, 5, 6, 7, 8, 10)):
            continue
        step = 8 if writable else r.blockfactor // 7
        k = DAYS.index(day) if day in DAYS else -1
        if k < 0 or addr != r.addr + k * step:
            continue
        name = san(r.stem).lower()
        if stem.lower() not in (name, f"schaltzeit_{name}", name.replace("schaltzeiten", "schaltzeit", 1)):
            continue
        used[tok].add(r.id)
        check_day_name(tok, ent, r, k)
        stats["weekly programs written"] += writable
        if writable and (r.type != 3 or r.fcw.lower() != "virtual_write" or r.block != 56):
            rep("WRITABLE program over a row that is not", tok, ent, f"T{r.type} {r.fcw} BL{r.block}")
        if not writable and int(ent.get("length", 0)) != 24:
            rep("a program day is not 24 bytes", tok, ent, str(ent.get("length")))
        return
    rep("program day matches no raw program", tok, ent, f"{hex(addr)} {day}")


def check_slot(tok, ent, rows, confirmed, gwg):
    """One record of a fault history: a step into the block, or the parameter
    of the procedure that reads one record."""
    addr, length = int(ent["address"]), int(ent.get("length", 0))
    prefix = [int(x) for x in ent.get("prefix", [])]
    hits = []
    for r in rows:
        # Without a BlockFactor the row is one record (FehlerHisFA01..20).
        records = r.blockfactor or 1
        if r.addr is None or not r.block or r.block % records:
            continue
        record = r.block // records
        # The component decodes a record's first 9 bytes, code and time.
        if length != record and not (ent.get("type") == "error_history" and length == 9 < record):
            continue
        if r.fcr == "Remote_Procedure_Call":
            hit = addr == r.addr and len(prefix) == 1 and prefix[0] < records
        else:
            hit = not prefix and addr >= r.addr and (addr - r.addr) % record == 0 and addr < r.addr + r.block
        if hit:
            hits.append((r, (prefix[0] if prefix else (addr - r.addr) // record) + 1))
    if hits:
        want = ACCESS.get(hits[0][0].fcr.lower()) if gwg else "rpc" if hits[0][0].fcr == "Remote_Procedure_Call" else None
        if ent.get("access") != want:
            rep("access of a fault slot differs", tok, ent, f"{ent.get('access')} want {want}")
        # A history can be there twice, as a block and as one row per record.
        used[tok].add(hits[0][0].id)
        if not any(slot_name_ok(ent, r, slot) for r, slot in hits):
            rep("NAME of a fault slot is another", tok, ent, f"{ent.get('name')} | raw {hits[0][0].stem}, slot {hits[0][1]}")
    elif not confirmed:
        rep("history slot matches no raw record", tok, ent, f"{hex(addr)} {prefix} L{length}")


# Keys whose value has no counterpart in the raw data, or none it is compared
# with (scripts/README.md, "Not compared").
NOT_COMPARED = {
    "platform", "entity_category", "device_class", "state_class", "accuracy_decimals", "disabled_by_default",
    "update_interval", "icon", "mode", "optimistic",
}  # fmt: skip
COMPARED = {
    "id", "name", "type", "address", "length", "byte_offset", "byte_length", "bit_mask", "status_offset", "access", "prefix",
    "converter", "scale", "value_offset", "signed", "filters.multiply", "filters.offset", "filters.lambda", "filters.invert",
    "unit_of_measurement", "options", "codes", "on_value", "off_value", "state_address", "min_value", "max_value", "step",
    "parts.address", "parts.factor", "target_address", "visual.min_temperature", "visual.max_temperature",
    "visual.temperature_step", "visual.target_temperature_step", "operating_mode.address", "operating_mode.presets.name",
    "operating_mode.presets.write", "operating_mode.presets.read", "operating_mode.presets.mode", "current_temperature",
    "target_temperature", "set_action",
}  # fmt: skip


def keys_of(value, path=""):
    if path in ("options", "codes", "set_action"):
        yield path
    elif isinstance(value, dict):
        for k, v in value.items():
            if not str(k).startswith("_"):
                yield from keys_of(v, f"{path}.{k}" if path else str(k))
    elif isinstance(value, list) and any(isinstance(v, dict) for v in value):
        for v in value:
            yield from keys_of(v, path)
    else:
        yield path


def check_keys(tok, ent):
    """Nothing an entity says goes past this check without a word."""
    for key in sorted(set(keys_of(ent)) - COMPARED - NOT_COMPARED):
        rep("KEY this check does not know", tok, ent, key)


def circuit(text):
    """The heating circuit a datapoint or an entity id names: "...A1M1" and
    "...A1" 1, "...M2", "HK2" and "hk2" 2. SM1, AM1 and EM1 are modules. 0 for
    none. KA1 is a coding."""
    m = re.search(r"A1M1|[Hh][Kk]([1-4])|(?<![SAE])M([1-4])(?!\d)|(?<!\bK)(?<!_K)A1(?!\d)", text)
    return 0 if m is None else int(m.group(1) or m.group(2) or 1)


def check_state(tok, ent, r, rows):
    """A command that shows its state at another register: one the unit has, as
    wide, of the same circuit."""
    at = int(ent["state_address"])
    states = [x for x in rows if x.addr == at and x.type in (1, 3) and x.fcr.lower() == r.fcr.lower()]
    says = f"{r.stem} {hex(r.addr)} reads {hex(at)}"
    if not any((x.block, x.bytes_, x.pos) == (r.block, r.bytes_, r.pos) for x in states):
        rep("STATE is read where the unit has no such row", tok, ent, says)
    elif not any(circuit(x.stem) == circuit(r.stem) for x in states):
        rep("STATE is another circuit's", tok, ent, f"{says} {states[0].stem}")
    else:
        rep("state is read at another row", tok, ent, f"{says} {states[0].stem}")


def check_companions():
    """The fault texts per burner-control chip, all of them, against the text
    files, and that every slot they extend is a slot of the catalogs."""
    want = collections.defaultdict(dict)
    for texts in (TXTDE, TXT):
        for k, v in texts.items():
            m = re.fullmatch(r"viessmann\.errorcode\.fa\.([0-9A-Fa-f]{2})\.([0-9A-Fa-f]{1,2})", k)
            if m and v.strip():
                want[m.group(1).upper()][int(m.group(2), 16)] = v.strip()
    have = {os.path.basename(p)[5:-5].upper(): p for p in glob.glob(os.path.join(CAT, "gfa", "chip_*.yaml"))}
    for chip in sorted(have.keys() ^ want.keys()):
        rep("FAULT TEXTS of a chip without a companion, or the reverse", "gfa", {"id": f"chip_{chip}"}, chip)
    for chip in sorted(have.keys() & want.keys()):
        with open(have[chip], encoding="utf-8") as fh:
            doc = yaml.load(fh.read().replace("!extend ", ""), Loader=L)
        ent = {"id": f"chip_{chip}"}
        slots = doc.get("text_sensor") or []
        if set(doc) != {"text_sensor"} or [s["id"] for s in slots] != [f"gfa_fehler_{n:02d}" for n in range(1, 21)]:
            rep("COMPANION extends other entities than the fault slots", "gfa", ent, str(sorted(doc)))
        for slot in slots:
            codes = {int(k): str(v) for k, v in slot["codes"].items()}
            stats["fault texts"] += len(codes)
            if set(slot) != {"id", "codes"} or codes != want[chip]:
                wrong = set(codes.items()) ^ set(want[chip].items())
                rep("FAULT TEXTS differ from the text file", "gfa", ent, f"{slot['id']} {len(wrong)} texts")
        stats["companions"] += 1


def limits_of(r):
    s = SCALE.get(r.conv, 1)
    return num(r.lower), num(r.upper), num(r.step) if s <= 1 else max(num(r.step) or 0, s)


def check_composite(tok, ent, flat, rows, gwg):
    """An entity made of others: climate, water heater, a value in several cells."""
    at = collections.defaultdict(list)
    for r in rows:
        at[r.addr].append(r)
    plat, vis = ent["_platform"], ent.get("visual", {})
    if "parts" in ent:
        stats["composite entities"] += 1
        check_own_name(tok, ent, OWN_NAMES["burner"])
        for part in ent["parts"]:
            cells = [r for r in at.get(int(part["address"]), []) if ACCESS.get(r.fcr.lower()) == ent.get("access")]
            # "(49) Laufzeit Brenner (* 100 h)"
            factors = {int(m.group(1)) if (m := re.search(r"\* ?(\d+)", lookup(r.e["Name"], TXTDE))) else 1 for r in cells}
            if int(part.get("factor", 1)) not in factors:
                rep("a part is not its raw row", tok, ent, f"{hex(int(part['address']))} factor {part.get('factor', 1)}")
    elif plat == "climate":
        stats["composite entities"] += 1
        check_own_name(tok, ent, f"{OWN_NAMES['circuit']} {circuit(ent['id'])}")
        want = (vis["min_temperature"], vis["max_temperature"], vis["temperature_step"])
        targets = [r for r in at.get(int(ent["target_address"]), []) if r.type == 3 and r.fcw]
        used_rows = {
            "setpoint": targets,
            "operating mode": [r for r in at.get(int(ent["operating_mode"]["address"]), []) if r.fcw],
        }
        for part, found_ in used_rows.items():
            if circuit(ent["id"]) not in {circuit(r.stem) for r in found_}:
                rep(f"climate {part} is another circuit's", tok, ent, " ".join(sorted(r.stem for r in found_)) or "no row")
        german = " ".join(lookup(r.e.get("Name"), TXTDE) for r in targets)
        if not re.search(r"(?i)raumtemp|raumsoll", german) or re.search(r"(?i)reduz|party|\bred\.", german):
            rep("climate sets another setpoint", tok, ent, f"{hex(int(ent['target_address']))} {german}")
        if not any(limits_of(r) == tuple(map(float, want)) for r in targets):
            rep("climate setpoint differs from its raw row", tok, ent, f"{hex(int(ent['target_address']))} {want}")
        mode = ent["operating_mode"]
        for preset in mode["presets"]:
            values = {int(preset["write"]), *map(int, preset["read"])}
            says = f"{hex(int(mode['address']))} {preset['name']} = {sorted(values)} {preset['mode']}"
            rows_ = [r for r in at.get(int(mode["address"]), []) if r.type == 3 and values <= {o for o, _ in r.options}]
            if not any(all(label_ok(preset["name"], o, v) for o, v in r.options if o in values) for r in rows_):
                rep("climate preset is no raw option", tok, ent, says)
            german = " ".join(option_texts(v)[1] or option_texts(v)[0] for r in rows_ for o, v in r.options if o in values)
            if (preset["mode"] == "off") != bool(OFF_MODES.search(german)):
                rep("climate preset has the wrong mode", tok, ent, f"{says} {german}")
    elif plat == "water_heater":
        stats["composite entities"] += 1
        check_own_name(tok, ent, OWN_NAMES["dhw"])
        text = json.dumps(ent, default=str)
        uses = set(re.findall(r"id\((\w+)\)", text)) - {ent["id"]}
        if not uses or not uses <= set(flat):
            rep("water heater names an entity that is not there", tok, ent, str(sorted(uses - set(flat))))
        want = [float(vis[k]) for k in ("min_temperature", "max_temperature", "target_temperature_step")]
        nums = [flat[u] for u in uses if u in flat and flat[u]["_platform"] == "number"]
        if not any([float(n[k]) for k in ("min_value", "max_value", "step")] == want for n in nums):
            rep("water heater range is not its number's", tok, ent, str(want))
        german = {r_id: lookup(r.e["Name"], TXTDE) for r in rows for r_id in [san(r.stem)]}
        shown, target = (
            re.findall(r"id\((\w+)\)\.state", str(ent.get(k))) for k in ("current_temperature", "target_temperature")
        )
        for ident, words in ((shown[-1], "temperatur"), (target[-1], "soll")):
            text = german.get(ident) or german.get(re.sub(r"_\d+$", "", ident), "")
            if not (
                re.search(r"warmwasser|speicher|trinkw|\bww", text, re.IGNORECASE)
                and re.search(words, text + ident, re.IGNORECASE)
            ):
                rep("water heater shows another datapoint", tok, ent, f"{ident} {text!r}")
        if set(re.findall(r"'number\.set': \{'id': '(\w+)'", str(ent["set_action"]))) != {target[-1]}:
            rep("water heater sets another datapoint", tok, ent, target[-1])
    elif ent.get("type") == "device_id":
        check_own_name(tok, ent, OWN_NAMES["device"])
        stats["the hub's own text sensors"] += 1
    else:
        rep("entity of an unknown kind", tok, ent, f"{plat} {ent.get('type')}")


owner = {}  # entity id -> its raw row, of the catalog at hand
SAME_ADDRESS = collections.defaultdict(list)  # the rows of the catalog at hand


def reading_of(ent):
    """What an entity is called and everything that decides its value."""
    keys = "type access prefix length byte_offset byte_length bit_mask converter scale value_offset signed filters"
    keys = [*keys.split(), "unit_of_measurement", "on_value", "off_value", "options"]
    address = f"{ent['_platform']} {ent.get('name')} at {int(ent['address']):#06x}"
    return " ".join([address, *(f"{k}={ent[k]}" for k in keys if k in ent)])


def check(tok, ent, flat, rows_by_id, gwg):
    plat = ent["_platform"]
    check_keys(tok, ent)
    if ent.get("platform") != "vitohome" or "address" not in ent:
        check_composite(tok, ent, flat, rows_by_id["*"], gwg)
        return
    typ = ent.get("type")
    eid = str(ent["id"])
    notes = " ".join(ent.get("_notes", []))
    confirmed = "# confirmed:" in notes
    addr = int(ent["address"])
    if typ == "error_history" or (typ == "raw" and "Fault history record" in notes):
        stats["fault history slots"] += 1
        check_codes(tok, ent)
        check_slot(tok, ent, rows_by_id["*"], confirmed, gwg)
        return
    if plat == "text" or (typ == "raw" and "weekly program" in notes):
        stats["weekly program days"] += 1
        check_day(tok, ent, rows_by_id["*"], plat == "text")
        return
    base = re.sub(r"_\d+$", "", eid)
    cands = [r for r in rows_by_id.get(eid, []) + rows_by_id.get(base, []) if r.addr == addr]
    if not cands:
        stats["added by a hardware finding"] += confirmed
        rep("no raw row of this device" + (" (hardware finding)" if confirmed else ""), tok, ent, reading_of(ent))
        return
    stats["entities matched"] += 1
    best = None
    for r in cands:
        probs = compare(tok, ent, r, gwg, plat, typ) + check_text(tok, ent, r) + check_filters(ent, r)
        if best is None or len(probs) < len(best[1]):
            best = (r, probs)
    r, probs = best
    used[tok].add(r.id)
    owner[eid] = r
    if "state_address" in ent:
        check_state(tok, ent, r, rows_by_id["*"])
    for cls, msg in probs:
        rep(
            cls + (" (hardware finding)" if confirmed else ""),
            tok,
            ent,
            f"{msg} | raw {r.token} {r.conv} f={r.factor} o={r.offset} {r.param} "
            f"BL{r.block}/B{r.bytes_}@{r.pos} bit{r.bitpos}+{r.bitlen} [{r.lower}..{r.upper}/{r.step}] {r.fcr}/{r.fcw} T{r.type}",
        )


def says_missing(r):
    """Whether a row is a sensor's status: 0 for one that works."""
    texts = {v: " ".join(option_texts(rr)[:2]) for v, rr in r.options}
    missing = re.compile(r"(?i)nicht vorhanden|bruch")
    works = re.search(r"(?i)\b(ok|o\.k\.|vorhanden)", texts.get(0, "")) and not missing.search(texts[0])
    return bool(works) and any(missing.search(t) for v, t in texts.items() if v)


# How the bytes of a text are read.
TEXT_TYPES = {"HexByte2AsciiByte": "ascii", "HexByte2UTF16Byte": "utf16"}


def compare(tok, ent, r, gwg, plat, typ):
    p = []
    acs = ent.get("access")
    fc = r.fcr.lower()
    want = ACCESS.get(fc) if gwg else {"gfa_read": "gfa", "remote_procedure_call": "rpc"}.get(fc)
    if (acs or None) != want and not (gwg and fc == "" and acs is None):
        p.append(("access differs", f"{acs} want {want}"))
    if acs == "rpc":
        pre = [int(x) for x in ent.get("prefix", [])]
        src = (r.a.get("PrefixRead" if plat != "button" else "PrefixWrite") or "").replace(" ", "")
        src = src[2:] if src[:2].lower() == "0x" else src
        if plat != "button" and pre != list(bytes.fromhex(src or "")):
            p.append(("rpc prefix differs", f"{pre} want {src}"))
        if plat == "button":
            return p + check_button(tok, ent, r)
    if plat in ("number", "select", "switch"):
        stats["writable entities"] += 1
        if r.type not in (2, 3) or r.mode not in ("ReadWrite", "Write"):
            p.append(("WRITABLE but raw row is read-only", f"type {r.type} mode {r.mode}"))
        if (r.fcw or "").lower() != "virtual_write" and not gwg:
            p.append(("WRITABLE without a usable FCWrite", r.fcw))
        if gwg and r.fcw.lower().replace("_write", "") != (acs or ""):
            p.append(("write mode differs from access", f"{r.fcw} vs {acs}"))
    blk = r.block or r.bytes_ or 1
    n_b = max(blk, int(ent.get("length", 1)), 48)
    length = int(ent.get("length", 1))
    text = TEXT_TYPES.get(r.conv)
    if typ != text and (text or typ in TEXT_TYPES.values()):
        p.append(("TEXT read another way", f"{typ or plat} | raw {r.conv}"))
    if typ in ("ascii", "utf16"):
        off, w = int(ent.get("byte_offset", 0)), int(ent.get("byte_length", 1)) if "byte_offset" in ent else length
        if off != r.pos or w != (r.bytes_ or r.block) or length != ("byte_offset" in ent and blk or w):
            p.append(("string field differs", f"{off}+{w} of {length} want {r.pos}+{r.bytes_} of {blk}"))
        return p
    if gwg and length not in (blk, r.bytes_):
        p.append(("read length is not the field's", f"{length} want {r.bytes_}"))
    if not gwg and acs in (None, "rpc") and length != blk and blk <= 48:
        p.append(("read length is not the block", f"{length} want {blk}"))
    if length > n_b:
        p.append(("reads past the block", f"{length} > {blk}"))
    if typ == "raw":
        if r.options or (r.conv in SCALE and r.param not in ("Array", "String")):
            p.append(("RAW bytes of a value the export describes", f"{r.conv} {r.param} {len(r.options)} options"))
        return p
    if plat in ("number", "select", "switch") and "byte_offset" not in ent and blk > (1 if r.bitlen else r.bytes_ or blk):
        p.append(("WRITABLE part of a block is not written as one", f"{r.bytes_} of {blk} bytes"))
    status = [x.stem for x in SAME_ADDRESS.get(r.addr, ()) if x.pos == r.pos + (r.bytes_ or 0) < blk and says_missing(x)]
    if plat == "sensor" and not r.bitlen and bool(status) != (ent.get("status_offset") is not None):
        p.append(("STATUS byte is not looked at" if status else "STATUS byte without a raw row", " ".join(status)))
    f = ent_field(ent)
    if plat == "binary_sensor":
        off, m = int(ent.get("byte_offset", 0)), int(ent.get("bit_mask", 0xFF))
        for b in payloads(n_b, r, off, 1):
            d = r.decode(b[:blk] if r.bitlen else b)
            if d is None:
                p.append(("bit outside the raw block", f"bit {r.bitpos}"))
                break
            if bool(b[off] & m) != bool(d[0]):
                if not r.bitlen and (r.bytes_ or r.block) > 1:
                    p.append(("binary_sensor reads one byte of a wider field", f"{r.bytes_} bytes"))
                else:
                    p.append(("BIT differs", f"off {off} mask {m:#x}"))
                break
        if r.options:
            on = {o for o, _ in r.options if o != 0}
            if 0 not in {o for o, _ in r.options}:
                p.append(("binary_sensor but the raw options have no 0", str(sorted(on))))
        return p
    # The integer both sides take from the block.
    bad = None
    off = int(ent.get("byte_offset", 0))
    for b in payloads(n_b, r, off, int(ent.get("byte_length", 1)) if "byte_offset" in ent else length):
        d = r.decode(b[:blk] if r.bitlen else b)
        if d is None:
            p.append(("bit field outside the raw block", f"bit {r.bitpos}+{r.bitlen} of {blk}"))
            return p
        if f(b)[0] != d[0]:
            bad = (b[:8].hex(), f(b)[0], d[0])
            break
    if bad:
        w = r.bytes_ or r.block
        if typ == "enum" and not r.bitlen and w > 1:
            p.append(
                (
                    "enum reads fewer bytes than the raw field",
                    f"reads {field_text(ent)} of {w} bytes, max option {max([o for o, _ in r.options] or [None])}",
                )
            )
        else:
            p.append(("FIELD differs", f"reads {field_text(ent)}"))
    if typ == "enum" or plat == "select":
        o_raw = collections.OrderedDict()
        for v, rr in r.options:
            o_raw.setdefault(v, []).append(rr)
        ent_o = {int(k): v for k, v in ent["options"].items()}
        width = int(ent.get("byte_length", 1)) if "byte_offset" in ent else length
        if max(ent_o) >= 256**width:
            p.append(("OPTION past the bytes read", f"{max(ent_o)} in {width}"))
        if r.conv != "NoConversion" and r.conv in SCALE:
            p.append(("OPTIONS over a scaled value", r.conv))
        if plat == "select" and len(ent_o) < 2:
            p.append(("WRITABLE with one option", str(sorted(ent_o))))
        for v, lbl in ent_o.items():
            stats["option labels"] += 1
            if v not in o_raw:
                p.append(("OPTION value not in the raw list", f"value {v}"))
            elif not any(label_ok(str(lbl), v, rr) for rr in o_raw[v]):
                p.append(("OPTION label differs", f"value {v}"))
        miss = [v for v in o_raw if v not in ent_o and v >= 0]
        if miss:
            p.append(("option missing", str(miss)))
        return p
    if plat == "switch":
        ov = {o for o, _ in r.options}
        on, off = int(ent.get("on_value", 1)), int(ent.get("off_value", 0))
        if ov and not {on, off} <= ov:
            p.append(("SWITCH value not in the raw list", f"{on}/{off} raw {sorted(ov)}"))
        if len(ov) > 2:
            p.append(("switch over more than two raw options", str(sorted(ov))))
        return p
    if plat not in ("sensor", "number"):
        return p
    stats["numeric entities"] += 1
    sc = r.scale()
    if sc is None:
        p.append(("numeric entity for a non-numeric conversion", r.conv))
        return p
    fac, offs, kind = sc
    w = 0 if r.bitlen else (r.bytes_ or r.block or 1)
    top = (1 << (r.bitlen or 8 * w)) - 1
    neg_unit = r.unit == "ecnUnit.dBm"
    for n in (1, 2, top // 3, top // 2, top):
        ev, es = ent_value(ent, n, w)
        cand = {"unsigned": n * fac + offs}
        if w:
            cand["signed"] = signed_of(n, w) * fac + offs
        if neg_unit:
            cand = {k: -v for k, v in cand.items()}
        tol = max(1e-6, abs(ev) * 1e-6)
        ok = [k for k, v in cand.items() if abs(v - ev) <= tol]
        if not ok:
            p.append(
                (
                    "VALUE differs, row has a stale-looking factor"
                    if kind == "noconv+factor"
                    else "VALUE differs" + (", fractional stepping" if num(r.step, 1) % 1 else ""),
                    f"raw {n}: {ev:g} want {cand}",
                )
            )
            break
    # Signedness: declared type against what is decoded.
    if w:
        _v, es = ent_value(ent, 0, w)
        lo = num(r.lower)
        if es != r.signed():
            why = f"lower border {r.lower}" if lo is not None else "no border"
            p.append(
                (
                    f"sign: entity {'signed' if es else 'unsigned'}, declared {r.param or 'nothing'}, "
                    + ("border < 0" if lo is not None and lo < 0 else "border >= 0" if lo is not None else "no border"),
                    why,
                )
            )
    if plat == "number":
        lo, hi, st = float(ent["min_value"]), float(ent["max_value"]), float(ent["step"])
        rl, ru, rs = num(r.lower), num(r.upper), num(r.step)
        if rl is None or ru is None:
            p.append(("NUMBER without raw borders", f"{lo}..{hi}"))
        else:
            if lo < rl - 1e-9 or hi > ru + 1e-9:
                p.append(("NUMBER allows more than the raw borders", f"{lo}..{hi}"))
            if lo > rl + 1e-9 or hi < ru - 1e-9:
                p.append(("number allows less than the raw borders", f"{lo}..{hi}"))
        if not hi > lo:
            p.append(("NUMBER with an empty range", f"{lo}..{hi}"))
        if rs is not None and abs(st - rs) > 1e-9:
            p.append(("number step differs", f"{st} want {rs}"))
        sfac = float(ent["scale"]) if "scale" in ent else CONV[ent.get("converter", "noconv")]
        vo = float(ent.get("value_offset", 0))
        es = ent.get("signed")
        es = ent.get("converter") in ("div2", "div10") if es is None else es
        for v in (lo, lo + st, hi):
            rawn = round((v - vo) / sfac)
            if abs(rawn * sfac + vo - v) > max(1e-6, abs(sfac) * 0.01):
                p.append(("NUMBER value off the raw grid", f"{v}"))
            a, z = (-(1 << (8 * w - 1)), (1 << (8 * w - 1)) - 1) if es and w else (0, top)
            if not a <= rawn <= z:
                p.append(("NUMBER value does not fit the field", f"{v} raw {rawn}"))
    return p


used = collections.defaultdict(set)
missing = collections.Counter()
missing_ex = {}
files = sorted(glob.glob(os.path.join(CAT, "*.yaml")))


# ---- What the editor hides (<stem>.setup.json) ----
# Vitosoft hides a menu or a datapoint while a rule holds; a datapoint is shown
# while any menu it sits in is. The setup file is evaluated beside the raw tables
# for one known setting at a time and for random setups.
menus_of = collections.defaultdict(list)
for r in raw["ecnEventTypeEventTypeGroupLink"]:
    menus_of[r["EventTypeId"]].append(r["EventTypeGroupId"])
rules_on = collections.defaultdict(list)  # ("event" or "menu", its id) -> ids of the rules that hide it
rule_of = {r["Id"]: r for r in raw["ecnDisplayConditionGroup"]}
NONE = ("", "-1", None)
nested = {r["ParentId"] for r in rule_of.values() if r.get("ParentId") not in NONE}
for rid, r in rule_of.items():
    if rid in nested or r.get("ParentId") not in NONE:
        continue  # composed rules, left out by design
    for kind, to in (("event", r.get("EventTypeIdDest")), ("menu", r.get("EventTypeGroupIdDest"))):
        if to not in NONE:
            rules_on[kind, to].append(rid)
conditions = collections.defaultdict(list)
for r in raw["ecnDisplayCondition"]:
    conditions[r["ConditionGroupId"]].append(r)
CHIP = ("chip",)


def fact_field(r, gwg):
    """The field a rule tests, or None where no probe reads it: another space
    than the unit's, over 4 bytes, or behind the start of a long block."""
    fc = r.fcr.lower()
    if fc == "gfa_read":
        return CHIP if r.addr == 0x4050 else None
    width = 1 if r.bitlen else r.bytes_ or r.block or 1
    readable = ACCESS.get(fc) is not None if gwg else fc == "virtual_read"
    block = r.block or r.bytes_ or 1
    at = (r.bitpos or 0) // 8 if r.bitlen else r.pos or 0
    if r.addr is None or not readable or width > 4 or (block > 8 and at):
        return None
    return (r.addr, fc, r.pos or 0, r.bitpos or 0, r.bitlen or 0, width)


def tests_of(rid, gwg):
    """A rule as (every test must hold, [(field, is equal, value)]), or None
    where a test cannot be made."""
    out = []
    for c in conditions[rid]:
        row, value = ev_by_id.get(c["EventTypeIdCondition"]), vals.get(c["EventTypeValueCondition"])
        number = (value or {}).get("EnumAddressValue", "")
        field = row and fact_field(Row(row), gwg)
        if not field or number == "" or c["Condition"] not in ("0", "1"):
            return None
        out.append((field, c["Condition"] == "0", int(float(number))))
    return (rule_of[rid]["Type"] == "1", out) if out else None


def holds(rule, known):
    """True, False, or None while it is open."""
    results = [None if known.get(f) is None else (known[f] == v) == equal for f, equal, v in rule[1]]
    decisive = not rule[0]
    return decisive if decisive in results else None if None in results else not decisive


def hidden(row, state):
    own, menus = row
    return any(state[r] for r in own) or (bool(menus) and all(any(state[r] for r in m) for m in menus))


def check_hides(tok, flat, rows_, owner, gwg):
    path = os.path.join(CAT, tok.lower() + ".setup.json")
    side = {"facts": {}, "rules": {}, "hides": []}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            side = json.load(fh)
    raw_rules = {}

    def usable(rids):
        for rid in rids:
            if rid not in raw_rules:
                raw_rules[rid] = tests_of(rid, gwg)
        return tuple(rid for rid in rids if raw_rules[rid])

    def raw_row(r):
        chains = []
        for gid in menus_of[r.id]:
            if grp.get(gid, {}).get("DataPointTypeId") != dp_of[tok]:
                continue
            chain, seen = [], set()
            while gid not in NONE and gid not in seen:
                seen.add(gid)
                chain += rules_on["menu", gid]
                gid = grp.get(gid, {}).get("ParentId")
            chains.append(usable(chain))
        return usable(rules_on["event", r.id]), tuple(chains) if chains and all(chains) else (), bool(chains)

    # The facts read what the raw rows hold.
    stems = collections.defaultdict(set)
    fields_of_side = {}
    by_key = collections.defaultdict(list)
    for r in rows_:
        by_key[r.addr, r.fcr.lower(), r.pos or 0, r.bitpos or 0, r.bitlen or 0, r.a.get("PrefixRead")].append(r)
    kept = {oid: raw_row(r) for oid, r in owner.items() if oid in flat}
    # A reset is a row that only writes to the field; it shows nothing.
    sigs = {k: [raw_row(r) for r in [r for r in rs if r.type != 2] or rs] for k, rs in by_key.items()}
    for rid in {*raw_rules, *side["rules"]}:
        for c in conditions[rid]:
            if (row := ev_by_id.get(c["EventTypeIdCondition"])) is not None and (f := fact_field(Row(row), gwg)):
                stems[Row(row).stem].add((f, c["EventTypeIdCondition"]))
    for tech, fact in side["facts"].items():
        found_ = stems.get(tech)
        if not found_:
            rep("HIDE fact is no raw row", tok, tech, fact["probe"])
            continue
        field, eid = min(found_, key=str)
        fields_of_side[tech] = field
        r = Row(ev_by_id[eid])
        want = norm(lookup(r.e.get("Name"), TXT) or lookup(r.e.get("Name"), TXTDE))
        if want and norm(fact["name"]) != want:
            rep("HIDE fact has another name", tok, tech, f"{fact['name']} | Vitosoft {want}")
        for v, rr in {v: rr for v, rr in reversed(r.options) if v >= 0}.items():
            label = fact.get("options", {}).get(str(v))
            if label is None or not label_ok(label, v, rr):
                rep("HIDE fact has another option", tok, tech, f"{v}: {label}")
        if field == CHIP or fact["probe"] == "gfa":
            if field != CHIP or fact["probe"] != "gfa":
                rep("HIDE fact is not the chip", tok, tech, fact["probe"])
            continue
        space, _, rest = fact["probe"].rpartition(":")
        address, size = rest.split("/")
        if int(address, 16) != r.addr or (space or None) != (ACCESS.get(r.fcr.lower()) if gwg else None):
            rep("HIDE fact reads another address", tok, tech, f"{fact['probe']} | raw {r.token} {r.fcr}")
        for b in payloads(48, r, fact["offset"], fact["width"]):
            value = int.from_bytes(b[fact["offset"] : fact["offset"] + fact["width"]], "little")
            if "mask" in fact:
                value = value >> fact["shift"] & fact["mask"]
            if (
                fact["offset"] + fact["width"] > int(size)
                or value % 256 ** fact["width"] != r.decode(b)[0] % 256 ** fact["width"]
            ):
                rep("HIDE fact reads other bits", tok, tech, f"{fact} | raw {r.token} @{r.pos} bit{r.bitpos}+{r.bitlen}")
                break
    side_rules = {
        rid: (rule["all"], [(fields_of_side.get(t), op == "==", v) for t, op, v in rule["tests"]])
        for rid, rule in side["rules"].items()
    }
    for rid, rule in side_rules.items():
        if rid not in rule_of or rule != tests_of(rid, gwg):
            rep("HIDE rule is another", tok, f"rule {rid}", str(side["rules"][rid]))
    side_rows = {oid: [(h["own"], h["menus"]) for h in g["rows"]] for g in side["hides"] for oid in g["ids"]}
    for oid in side_rows.keys() - flat.keys():
        rep("HIDE names an entity that is not there", tok, oid, "")
    # One case per combination of raw rows and setup rows.
    cases = {}
    entities_at = collections.defaultdict(list)
    for oid, r in owner.items():
        if oid in flat:
            entities_at[r.addr, r.fcr.lower(), r.pos or 0, r.bitpos or 0, r.bitlen or 0, r.a.get("PrefixRead")].append(oid)
    for key, oids in entities_at.items():
        # What no menu shows has only the rules of its own row.
        shown = [s for s in sigs[key] if s[2]] or [kept[o] for o in oids]
        case = (json.dumps(shown), json.dumps([(side_rows.get(o), kept[o]) for o in oids]))
        cases.setdefault(case, (shown, oids))
    asked = collections.defaultdict(set)
    for _all, tests in [t for t in raw_rules.values() if t]:
        for f, _equal, v in tests:
            asked[f] |= {v, v + 1}
    rnd = random.Random(tok)
    setups = [{f: v} for f, values in asked.items() for v in sorted(values)]
    setups += [{f: rnd.choice(sorted(values)) for f, values in asked.items()} for _ in range(60)]
    stats["setups compared"] += len(setups)
    for known in setups:
        state = {rid: holds(rule, known) for rid, rule in raw_rules.items() if rule}
        side_state = {rid: holds(rule, known) for rid, rule in side_rules.items()}
        for case, (shown, oids) in list(cases.items()):
            gone = all(hidden(s[:2], state) for s in shown)
            off = {o: bool(side_rows.get(o)) and all(hidden(s, side_state) for s in side_rows[o]) for o in oids}
            says = " ".join(f"{'chip' if f == CHIP else hex(f[0])}={v}" for f, v in list(known.items())[:3])
            if not gone and all(off.values()):
                rep("HIDDEN though Vitosoft shows it", tok, oids[0], says)
            elif gone and (left := [o for o in oids if not off[o] and kept[o] in shown]):
                rep("SHOWN though Vitosoft hides it", tok, left[0], says)
            elif wrong := [o for o in oids if off[o] and kept[o][2] and not hidden(kept[o][:2], state)]:
                rep("HIDDEN though Vitosoft shows its row", tok, wrong[0], says)
            else:
                continue
            del cases[case]
    # Burner-control datapoints are offered for the chips whose menus have them:
    # each for its own row's, those of one field together for all of its rows'.
    if gwg:
        return
    chips = {v for f, vs in asked.items() if f == CHIP for v in vs} & CHIPS
    for key, oids in entities_at.items():
        oids = [o for o in oids if kept[o][2]]
        tags = {o: re.search(r"gfa=([0-9A-F,]+)", " ".join(flat[o].get("_notes", []))) for o in oids}
        if key[1] != "gfa_read" or not any(tags.values()):
            continue
        listed = {o: {int(c, 16) for c in m.group(1).split(",")} if m else CHIPS for o, m in tags.items()}
        for chip in sorted(chips):
            state = {rid: holds(rule, {CHIP: chip}) for rid, rule in raw_rules.items() if rule}
            there = any(not hidden(s[:2], state) for s in sigs[key] if s[2])
            missed = [o for o in oids if kept[o][2] and not hidden(kept[o][:2], state) and chip not in listed[o]]
            if there != any(chip in c for c in listed.values()) or missed:
                rep(
                    "CHIP list differs from the menus",
                    tok,
                    (missed or oids)[0],
                    f"{chip:02X} {sorted(listed[(missed or oids)[0]])}",
                )


CHIPS = {int(m.group(1), 16) for k in TXTDE if (m := re.match(r"viessmann\.errorcode\.fa\.([0-9A-Fa-f]{2})\.", k))}


def work(path):
    for c in (found, stats, used, missing, missing_ex):
        c.clear()
    tok, flat, comments, whole = entities(path)
    if ONLY and tok != ONLY:
        return None
    stats["catalogs"] += 1
    dp = dp_of[tok]
    gwg = "GWG" in tok.upper().split("_")
    ids = dict.fromkeys(direct[dp])
    ids.update(dict.fromkeys(sorted(menu[dp])))
    rows_ = [Row(ev_by_id[i]) for i in ids if i in ev_by_id]
    by = collections.defaultdict(list)
    SAME_ADDRESS.clear()
    for r in rows_:
        by[san(r.stem)].append(r)
        by["*"].append(r)
        SAME_ADDRESS[r.addr].append(r)
    owner.clear()
    for ent in flat.values():
        stats["entities"] += 1
        check(tok, ent, flat, by, gwg)
        check_apart(tok, ent)
    check_hides(tok, flat, rows_, owner, gwg)
    # Completeness: raw rows with no entity.
    addrs_emitted = collections.defaultdict(set)
    for e in flat.values():
        if "address" in e and isinstance(e.get("address"), int):
            addrs_emitted[(e["address"], e.get("access"))].add(e["id"])
    ctext = "\n".join(comments) + whole
    for r in rows_:
        stats["raw rows"] += 1
        if r.id in used[tok]:
            stats["raw rows emitted"] += 1
            continue
        a_ = ACCESS.get(r.fcr.lower()) if gwg else {"gfa_read": "gfa", "remote_procedure_call": "rpc"}.get(r.fcr.lower())
        if r.addr is None:
            why = "no address"
        elif r.addr in (0xF8, 0xF9, 0xFA, 0xFB):
            why = "identification"
        elif f"@ 0x{r.addr:04X}:" in ctext:
            why = "in the comment list"
        elif addrs_emitted.get((r.addr, a_)):
            why = "address emitted under another row"
        elif r.fcr.lower() not in ("virtual_read", "") and not gwg and a_ is None:
            why = f"unreachable {r.fcr}"
        elif gwg and (a_ in (None, "kmbus_eeprom") or r.addr > 0xFF):
            why = "gwg unreachable"
        elif r.stem.startswith("nvi"):
            why = "LON input"
        elif r.type == 2:
            why = "write only"
        elif a_ == "rpc":
            why = "rpc"
        elif r.mapping or "Error" in r.token or "Fehler" in r.token:
            why = "program or history read under another row"
        else:
            why = "UNEXPLAINED"
        missing[why] += 1
        missing_ex.setdefault(why, []).append(f"{tok}:{r.token}:{r.fcr}:{r.conv}:T{r.type}")
    return dict(found), dict(stats), dict(missing), dict(missing_ex)


with multiprocessing.get_context("fork").Pool(min(8, os.cpu_count() or 1)) as pool:
    parts = [x for x in pool.imap(work, files, chunksize=2) if x]
for c in (found, stats, used, missing, missing_ex):
    c.clear()
check_companions()
parts.append((dict(found), dict(stats), {}, {}))
for c in (found, stats):
    c.clear()
for f_, s_, m_, e_ in parts:
    for k, v in f_.items():
        found[k] += v
    stats.update(s_)
    missing.update(m_)
    for k, v in e_.items():
        missing_ex.setdefault(k, []).extend(v)

print("== stats", LANG)
for k, v in stats.most_common():
    print(f"{v:8d}  {k}")
print("== differences")
for cls, lst in sorted(found.items(), key=lambda kv: -len(kv[1])):
    ex = {}
    for t, i, m in lst:
        ex.setdefault((i, m), []).append(t)
    print(f"{len(lst):7d} in {len({t for t, _, _ in lst}):3d} catalogs, {len(ex):5d} distinct  {cls}")
    for (i, m), toks in sorted(ex.items(), key=lambda kv: -len(kv[1]))[:3]:
        print(f"          {i} ({toks[0]} +{len(toks) - 1}): {m}"[:330])
print("== raw rows without an entity")
for k, v in missing.most_common():
    print(f"{v:8d}  {k}   e.g. {missing_ex[k][0]}")
if JSON:
    with open(JSON, "w", encoding="utf-8") as _f:
        json.dump({"found": found, "missing": missing_ex, "stats": stats}, _f, ensure_ascii=False, indent=0)
