"""Composite entities a catalog builds from its own: a DHW water_heater and a
climate per heating circuit.

The water_heater is ESPHome's template platform over two entities of the
catalog, the DHW setpoint number and a DHW temperature sensor, found by id in
a fixed preference order. The climate is the component's own platform at the
circuit's room setpoint and operating-mode addresses. Its presets come from
the operating-mode select's options; the mode each preset gets comes from
Vitosoft's German label, and a label these rules do not know leaves the
circuit without a climate.

GWG catalogs get the burner hours instead: one sensor that reads the two
codings holding hundreds and units (`parts:`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

from .constants import TAG_PREFIX, _ui
from .models import Event
from .transforms import _enum_options

# Preference order: the operating setpoint before codings; the top or only
# tank sensor before others.
DHW_SETPOINT_IDS = ("Bedien_WW_Solltemperatur", "Bedien_WW_Solltemperatur_60", "WPR_WW_Temp_soll")
DHW_TEMPERATURE_IDS = (
    "TiefpassTemperaturwert_STS1",
    "TiefpassTemperaturwertWW1",
    "WPR3_WW_Temperatur_Oben",
    "NRF_TiefpassTemperaturwert_STS",
)

_CIRCUIT = {"A1M1": 1, "A1": 1, "M1": 1, "M2": 2, "M3": 3}
_SETPOINT = re.compile(r"BedienRTSolltemperatur(A1M1|A1|M1|M2|M3)$")
_MODE = re.compile(r"BedienteilBA_GWG(A1M1|A1|M1|M2|M3)$")
# Operating-mode labels (German, lower case) per climate mode, in the order a
# bare mode call from Home Assistant should pick: the first preset of a mode
# is the one written. Heating with the time program first; DHW-only before
# shutting down.
HEAT_LABELS = ("heizen + ww", "dauernd normal", "dauernd reduziert")
OFF_LABELS = ("nur ww", "abschalt")

DHW_ID = "vitohome_dhw"

# GWG codings (49) and (50): burner hours, hundreds and units.
BURNER_HUNDREDS_ID = "GWG_BEMK49Brennerlaufzeit100"
BURNER_UNITS_ID = "GWG_BEMK50Brennerlaufzeit"
BURNER_HOURS_ID = "vitohome_burner_hours"


@dataclass
class _Entity:
    platform: str
    id: str
    lines: list[str]
    access: str | None = None
    address: int | None = None
    length: int | None = None
    converter: str | None = None
    min_value: float | None = None
    max_value: float | None = None
    step: float | None = None
    options: dict[int, str] = field(default_factory=dict)


def _num(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def _parse(platform: str, chunk: list[str]) -> _Entity | None:
    """The fields of one live entity chunk (two-space indented YAML)."""
    lines = [ln.removeprefix("  ") for ln in chunk]
    if not any(ln.startswith("- platform: vitohome") for ln in lines):
        return None
    ent = _Entity(platform=platform, id="", lines=lines)
    for ln in lines:
        if m := re.match(r"  (\w+): (.*)$", ln):
            key, val = m.group(1), m.group(2).split("  #")[0].strip()
            if key == "id":
                ent.id = val
            elif key == "access":
                ent.access = val
            elif key == "address":
                ent.address = int(val, 16)
            elif key == "length":
                ent.length = int(val)
            elif key == "converter":
                ent.converter = val
            elif key in ("min_value", "max_value", "step"):
                setattr(ent, key, _num(val))
        elif m := re.match(r"    (0x[0-9A-Fa-f]+|\d+): \"(.*)\"$", ln):
            ent.options[int(m.group(1), 0)] = m.group(2)
    return ent if ent.id else None


def _entities(buckets: dict) -> dict[str, _Entity]:
    out: dict[str, _Entity] = {}
    for platform, chunks in buckets.items():
        for _key, _label, chunk in chunks:
            ent = _parse(platform, chunk)
            if ent is not None:
                out[ent.id] = ent
    return out


def _fmt(value: float) -> str:
    return f"{value:g}"


def _cpp_float(value: float) -> str:
    """A C++ float literal: 10.0f, 0.5f."""
    return f"{float(value)!r}f"


def dhw_water_heater(ents: dict[str, _Entity], lang: str) -> list[str] | None:
    """The template water_heater over the DHW setpoint number and temperature
    sensor, or None when the catalog lacks either."""
    setpoint = next((ents[i] for i in DHW_SETPOINT_IDS if i in ents and ents[i].platform == "number"), None)
    temp = next((ents[i] for i in DHW_TEMPERATURE_IDS if i in ents and ents[i].platform == "sensor"), None)
    if setpoint is None or temp is None or setpoint.access or temp.access:
        return None
    if setpoint.min_value is None or setpoint.max_value is None:
        return None
    lo, hi, step = setpoint.min_value, setpoint.max_value, setpoint.step or 1
    sp, tp = setpoint.id, temp.id
    return [
        TAG_PREFIX + "circuit=dhw",
        f"# Built from {sp} (setpoint)",
        f"# and {tp} (temperature); the catalog editor takes both along.",
        "# optimistic: the set action reads the requested target back from it.",
        "- platform: template",
        f'  name: "{_ui(lang, "dhw")}"',
        f"  id: {DHW_ID}",
        "  optimistic: true",
        "  disabled_by_default: true",
        "  visual:",
        f"    min_temperature: {_fmt(lo)}",
        f"    max_temperature: {_fmt(hi)}",
        f"    target_temperature_step: {_fmt(step)}",
        "  current_temperature: |-",
        f"    if (!id({tp}).has_state()) return {{}};",
        f"    return id({tp}).state;",
        "  target_temperature: |-",
        f"    if (!id({sp}).has_state()) return {{}};",
        f"    return id({sp}).state;",
        "  set_action:",
        "    - if:",
        "        condition:",
        "          lambda: |-",
        f"            const float t = id({DHW_ID}).get_target_temperature();",
        f"            if (std::isnan(t) || t < {_cpp_float(lo)} || t > {_cpp_float(hi)}) return false;",
        f"            return !id({sp}).has_state() || t != id({sp}).state;",
        "        then:",
        "          - number.set:",
        f"              id: {sp}",
        f'              value: !lambda "return id({DHW_ID}).get_target_temperature();"',
    ]


def _presets(mode: _Entity, ev: Event | None) -> list[tuple[str, int, str]] | None:
    """(name, value, climate mode) per option, in the order a bare mode call
    picks; None when a German label is not one the rules know."""
    if ev is None or not mode.options:
        return None
    german = {v: label.strip().lower() for v, label in _enum_options(ev, german=True)}
    if set(german) != set(mode.options):
        return None
    order = {label: n for n, label in enumerate(HEAT_LABELS + OFF_LABELS)}
    if any(label not in order for label in german.values()):
        return None
    return [
        (mode.options[value], value, "heat" if german[value] in HEAT_LABELS else "off")
        for value in sorted(german, key=lambda v: order[german[v]])
    ]


def heating_climates(ents: dict[str, _Entity], events: dict[str, Event], lang: str) -> list[list[str]]:
    """One climate per circuit with a whole-degree room setpoint (1 byte, no
    conversion) and an operating-mode select whose labels the rules know."""
    setpoints = {_CIRCUIT[m.group(1)]: e for i, e in ents.items() if (m := _SETPOINT.match(i)) and e.platform == "number"}
    modes = {_CIRCUIT[m.group(1)]: e for i, e in ents.items() if (m := _MODE.match(i)) and e.platform == "select"}
    out = []
    for circuit in sorted(set(setpoints) & set(modes)):
        sp, mode = setpoints[circuit], modes[circuit]
        if sp.access or mode.access or sp.length != 1 or (sp.converter or "noconv") != "noconv":
            continue
        if sp.min_value is None or sp.max_value is None or sp.address is None or mode.address is None:
            continue
        lo, hi = sp.min_value, sp.max_value
        if lo != int(lo) or hi != int(hi) or not 0 <= lo <= hi <= 255:
            continue
        presets = _presets(mode, events.get(mode.id))
        if not presets:
            continue
        lines = [
            TAG_PREFIX + f"circuit=hk{circuit}",
            f"# Reads and writes the room setpoint ({sp.id}, 0x{sp.address:04X}) and",
            f"# the operating mode ({mode.id}, 0x{mode.address:04X}) itself. The mode",
            "# each preset sets comes from Vitosoft's label: check it on the unit.",
            "- platform: vitohome",
            f'  name: "{_ui(lang, "heating_circuit")} {circuit}"',
            f"  id: vitohome_hk{circuit}",
            f"  target_address: 0x{sp.address:04X}",
            "  disabled_by_default: true",
            "  visual:",
            f"    min_temperature: {int(lo)}",
            f"    max_temperature: {int(hi)}",
            "    temperature_step: 1",
            "  operating_mode:",
            f"    address: 0x{mode.address:04X}",
            "    presets:",
        ]
        for name, value, climate_mode in presets:
            quoted = name.replace("\\", "\\\\").replace('"', '\\"')
            lines.append(
                f'      - {{name: "{quoted}", write: 0x{value:02X}, read: [0x{value:02X}], mode: "{climate_mode}"}}'
            )
        out.append(lines)
    return out


def gwg_burner_hours(ents: dict[str, _Entity], lang: str) -> list[str] | None:
    """One sensor over the GWG codings (49) and (50), burner hours in hundreds
    and units (docs/gwg_protocol.md), or None when the catalog lacks either."""
    hundreds, units = ents.get(BURNER_HUNDREDS_ID), ents.get(BURNER_UNITS_ID)
    if hundreds is None or units is None or hundreds.address is None or units.address is None:
        return None
    if hundreds.access != "eeprom" or units.access != "eeprom" or hundreds.length != 1 or units.length != 1:
        return None
    if hundreds.max_value != 99 or units.max_value != 99:
        return None
    return [
        f"# 100 x {hundreds.id} (0x{hundreds.address:04X}) + {units.id} (0x{units.address:04X}),",
        "# read together: a carry between the two cells is never published. The",
        "# controller counts to 9999 h and starts again at 0; once it has, add",
        "# `filters: [offset: 10000]` for the total.",
        "- platform: vitohome",
        f'  name: "{_ui(lang, "burner_hours")}"',
        f"  id: {BURNER_HOURS_ID}",
        "  access: eeprom",
        "  parts:",
        f"    - {{address: 0x{hundreds.address:04X}, factor: 100}}",
        f"    - {{address: 0x{units.address:04X}}}",
        '  unit_of_measurement: "h"',
        "  device_class: duration",
        "  state_class: total_increasing",
        "  accuracy_decimals: 0",
        '  icon: "mdi:fire"',
        "  disabled_by_default: true",
        "  update_interval: 600s",
    ]


def gwg_composites(buckets: dict, lang: str) -> dict[str, list[list[str]]]:
    """{"sensor": [chunk]} for a GWG catalog; the sensor platform already has
    a section, so the renderer files these into it."""
    burner_hours = gwg_burner_hours(_entities(buckets), lang)
    return {"sensor": [burner_hours]} if burner_hours else {}


def composites(buckets: dict, events: dict[str, Event], lang: str) -> dict[str, list[list[str]]]:
    """{"water_heater": [chunk], "climate": [chunk, ...]}, each chunk the lines
    of one entity, unindented; platforms without one are left out."""
    ents = _entities(buckets)
    out: dict[str, list[list[str]]] = {}
    dhw = dhw_water_heater(ents, lang)
    if dhw:
        out["water_heater"] = [dhw]
    climates = heating_climates(ents, events, lang)
    if climates:
        out["climate"] = climates
    return out
