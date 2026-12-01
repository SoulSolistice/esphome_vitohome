"""Composite entities (scripts/vitocatalog/composite.py) and read-only on/off
states as binary sensors.

* A catalog with a DHW setpoint number and a DHW temperature sensor gets a
  template water_heater over them.
* A heating circuit with a whole-degree room setpoint and an operating-mode
  select whose German labels the rules know gets a climate; the first preset
  of a mode is the one a bare mode call writes.
* A read-only on/off pair with off = 0 is a binary_sensor.

    python -m pytest tests/unit/test_gen_catalog_composite.py -q
"""

import os
import re
import sys

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SCRIPTS = os.path.join(_REPO_ROOT, "scripts")
for _p in (_SCRIPTS, _REPO_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from vitocatalog import composite  # noqa: E402

_CATALOGS = os.path.join(_REPO_ROOT, "example", "catalogs")


def _catalog(name, lang="de"):
    with open(os.path.join(_CATALOGS, lang, name), encoding="utf-8") as fh:
        return fh.read()


def _section(text, platform):
    m = re.search(rf"^{platform}:\n((?:(?:  .*)?\n)+)", text, re.M)
    return m.group(1) if m else ""


def _chunk(platform, *lines):
    return ((0,), "", ["  " + ln for ln in ("- platform: vitohome", *lines)])


def _buckets(**platforms):
    return {p: chunks for p, chunks in platforms.items()}


_SETPOINT = _chunk(
    "number", "  id: Bedien_WW_Solltemperatur", "  address: 0x6300", "  length: 1", "  min_value: 10", "  max_value: 60"
)
_TEMP = _chunk("sensor", "  id: TiefpassTemperaturwertWW1", "  address: 0x0812", "  length: 2")


def test_the_dhw_water_heater_uses_the_setpoint_and_the_temperature():
    lines = composite.dhw_water_heater(composite._entities(_buckets(number=[_SETPOINT], sensor=[_TEMP])), "de")
    text = "\n".join(lines)
    assert "- platform: template" in text
    assert 'name: "Warmwasser"' in text
    assert "return id(TiefpassTemperaturwertWW1).state;" in text
    assert "return id(Bedien_WW_Solltemperatur).state;" in text
    assert "t < 10.0f || t > 60.0f" in text
    assert "    min_temperature: 10" in lines and "    max_temperature: 60" in lines


def test_no_water_heater_without_a_temperature_sensor():
    assert composite.dhw_water_heater(composite._entities(_buckets(number=[_SETPOINT])), "de") is None


def test_the_operating_setpoint_wins_over_a_coding():
    coding = _chunk("number", "  id: K58_KonfiWW_Solltemperatur2", "  min_value: 10", "  max_value: 60")
    ents = composite._entities(_buckets(number=[coding, _SETPOINT], sensor=[_TEMP]))
    assert "id: Bedien_WW_Solltemperatur" in "\n".join(composite.dhw_water_heater(ents, "de"))


def test_the_reference_catalog_has_the_water_heater_and_three_climates():
    text = _catalog("vscotho1_72.yaml")
    dhw = _section(text, "water_heater")
    assert "id: vitohome_dhw" in dhw and "id(TiefpassTemperaturwertWW1)" in dhw
    climate = _section(text, "climate")
    assert re.findall(r"id: (vitohome_hk\d)", climate) == ["vitohome_hk1", "vitohome_hk2", "vitohome_hk3"]
    hk1 = climate.split("\n\n")[0]
    assert "target_address: 0x2306" in hk1 and "address: 0x2323" in hk1
    presets = re.findall(r'name: "([^"]*)", write: (0x\w\w), read: \[(0x\w\w)\], mode: "(\w+)"', hk1)
    assert presets == [
        ("Heizen + WW", "0x02", "0x02", "heat"),
        ("Dauernd Normal", "0x04", "0x04", "heat"),
        ("Dauernd Reduziert", "0x03", "0x03", "heat"),
        ("Nur WW", "0x01", "0x01", "off"),
        ("Abschalt", "0x00", "0x00", "off"),
    ]


def test_the_english_catalog_names_them_in_english_with_the_same_modes():
    text = _catalog("vscotho1_72.yaml", "en")
    assert 'name: "Domestic hot water"' in _section(text, "water_heater")
    climate = _section(text, "climate")
    assert 'name: "Heating circuit 1"' in climate
    assert re.findall(r'mode: "(\w+)"', climate.split("\n\n")[0]) == ["heat", "heat", "heat", "off", "off"]


def test_a_label_the_rules_do_not_know_leaves_no_climate(monkeypatch):
    mode = composite._Entity(platform="select", id="BedienteilBA_GWGA1", lines=[], options={0: "Aus", 1: "Party"})
    monkeypatch.setattr(composite, "_enum_options", lambda ev, german=False: [(0, "Abschalt"), (1, "Party")])
    assert composite._presets(mode, object()) is None


def test_a_gwg_catalog_gets_no_composites():
    text = _catalog("gwg_vbes_03.yaml")
    assert not _section(text, "water_heater") and not _section(text, "climate")


def test_a_read_only_on_off_state_is_a_binary_sensor():
    text = _catalog("v200kw2.yaml")
    assert "id: HK_PumpenzustandA1M1" in _section(text, "binary_sensor")
    assert "id: HK_PumpenzustandA1M1" not in _section(text, "text_sensor")
