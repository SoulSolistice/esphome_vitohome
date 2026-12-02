"""A sensor over several cells (`parts:`, VitoPartsSensor) and the GWG burner
hours the catalogs build with it.

* The schema takes two to four parts, most significant first, and no
  procedure call; a plain sensor is unchanged.
* The hub's checks see the parts: GWG's one-byte addresses and the entity
  count, one more per part after the first.
* Every GWG catalog with the codings (49) and (50) gets the sensor, first in
  its sensor section.

    python -m pytest tests/unit/test_parts_sensor.py -q
"""

import os
import re
import sys

import pytest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SCRIPTS = os.path.join(_REPO_ROOT, "scripts")
for _p in (_SCRIPTS, _REPO_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import esphome.config_validation as cv  # noqa: E402
from esphome.const import CONF_ID, CONF_NAME  # noqa: E402
from esphome.core import CORE  # noqa: E402
import esphome.final_validate as fv  # noqa: E402
from vitocatalog import composite  # noqa: E402

from components.vitohome import (  # noqa: E402
    CONF_ACCESS,
    CONF_PARTS,
    CONF_PROTOCOL,
    CONF_VITOHOME_ID,
    _entity_capacity_upper_bound,
    _final_validate,
    read_access,
)
from components.vitohome.sensor import CONFIG_SCHEMA as SENSOR_SCHEMA  # noqa: E402

_HUB_ID = "vito_test_hub"
_CATALOGS = os.path.join(_REPO_ROOT, "example", "catalogs")


@pytest.fixture(autouse=True)
def _fresh_core():
    CORE.reset()
    yield
    CORE.reset()


_SEQ = iter(range(10000))


def _parts(*parts, **extra):
    cfg = {"name": f"Parts {next(_SEQ)}", "access": "eeprom", "parts": list(parts)}
    cfg.update(extra)
    return cfg


_HUNDREDS = {"address": 0x18, "factor": 100}
_UNITS = {"address": 0x17}


# --- schema --------------------------------------------------------------------


def test_two_parts_validate_with_defaults():
    cfg = SENSOR_SCHEMA(_parts(_HUNDREDS, _UNITS))
    assert [(p["address"], p["length"], p["factor"]) for p in cfg[CONF_PARTS]] == [(0x18, 1, 100), (0x17, 1, 1)]
    assert str(cfg["id"].type) == "vitohome::VitoPartsSensor"


def test_a_plain_sensor_stays_a_vito_sensor():
    cfg = SENSOR_SCHEMA({"name": f"Plain {next(_SEQ)}", "address": 0x17, "length": 1})
    assert str(cfg["id"].type) == "vitohome::VitoSensor"


def test_factors_must_descend():
    with pytest.raises(cv.Invalid, match="most significant first"):
        SENSOR_SCHEMA(_parts(_UNITS, _HUNDREDS))
    with pytest.raises(cv.Invalid, match="most significant first"):
        SENSOR_SCHEMA(_parts({"address": 0x18, "factor": 100}, {"address": 0x17, "factor": 100}))


@pytest.mark.parametrize("count", [1, 5])
def test_two_to_four_parts(count):
    parts = [{"address": n, "factor": 10 ** (count - n)} for n in range(count)]
    with pytest.raises(cv.Invalid):
        SENSOR_SCHEMA(_parts(*parts))


def test_parts_take_no_single_datapoint_keys():
    with pytest.raises(cv.Invalid):
        SENSOR_SCHEMA(_parts(_HUNDREDS, _UNITS, address=0x17))
    with pytest.raises(cv.Invalid):
        SENSOR_SCHEMA(_parts(_HUNDREDS, _UNITS, converter="div10"))


def test_parts_refuse_a_procedure_call():
    with pytest.raises(cv.Invalid, match="cannot read parts"):
        SENSOR_SCHEMA(_parts(_HUNDREDS, _UNITS, access="rpc"))


def test_parts_take_gfa():
    assert str(SENSOR_SCHEMA(_parts({"address": 0x4050, "factor": 256}, {"address": 0x4051}, access="gfa"))["access"])


# --- hub checks ------------------------------------------------------------------


def _hub_entity(*parts):
    return {
        "platform": "vitohome",
        CONF_NAME: "dp",
        CONF_VITOHOME_ID: _HUB_ID,
        CONF_ACCESS: read_access("eeprom"),
        CONF_PARTS: [{"address": a, "length": 1, "factor": f} for a, f in parts],
    }


def _validate(protocol, full):
    token = fv.full_config.set(full)
    try:
        return _final_validate({CONF_PROTOCOL: protocol, CONF_ID: _HUB_ID})
    finally:
        fv.full_config.reset(token)


def test_gwg_refuses_a_part_above_one_byte():
    with pytest.raises(cv.Invalid, match=r"parts\[1\]\.address 0x0117"):
        _validate("GWG", {"sensor": [_hub_entity((0x18, 100), (0x117, 1))]})


def test_gwg_accepts_one_byte_parts():
    _validate("GWG", {"sensor": [_hub_entity((0x18, 100), (0x17, 1))]})


def test_each_part_after_the_first_counts_as_an_entity():
    full = {"sensor": [_hub_entity((0x18, 100), (0x17, 1)), _hub_entity((3, 10000), (2, 100), (1, 1))]}
    assert _entity_capacity_upper_bound(full, _HUB_ID, has_clock=False) == 2 + 1 + 2


# --- catalogs --------------------------------------------------------------------


def _entity(id_, address, max_value=99, access="eeprom"):
    lines = [
        "- platform: vitohome",
        f"  id: {id_}",
        f"  address: 0x{address:04X}",
        f"  access: {access}  # Vitosoft EEPROM_READ / EEPROM_WRITE",
        "  length: 1",
        f"  max_value: {max_value}",
    ]
    return ((0,), "", ["  " + ln for ln in lines])


def _ents(*chunks):
    return composite._entities({"number": list(chunks)})


def test_the_burner_hours_read_hundreds_then_units():
    lines = composite.gwg_burner_hours(
        _ents(_entity(composite.BURNER_HUNDREDS_ID, 0x18), _entity(composite.BURNER_UNITS_ID, 0x17)), "en"
    )
    text = "\n".join(lines)
    assert 'name: "Burner hours"' in text
    assert "  access: eeprom" in text
    assert "    - {address: 0x0018, factor: 100}\n    - {address: 0x0017}" in text
    assert "state_class: total_increasing" in text


@pytest.mark.parametrize(
    "chunks",
    [
        [_entity(composite.BURNER_HUNDREDS_ID, 0x18)],
        [_entity(composite.BURNER_HUNDREDS_ID, 0x18), _entity(composite.BURNER_UNITS_ID, 0x17, max_value=255)],
        [_entity(composite.BURNER_HUNDREDS_ID, 0x18, access="be"), _entity(composite.BURNER_UNITS_ID, 0x17)],
    ],
)
def test_no_burner_hours_without_both_eeprom_digits(chunks):
    assert composite.gwg_burner_hours(_ents(*chunks), "de") is None


@pytest.mark.parametrize("lang", ["de", "en"])
def test_every_gwg_catalog_with_both_codings_carries_the_sensor(lang):
    names = sorted(n for n in os.listdir(os.path.join(_CATALOGS, lang)) if n.startswith("gwg_") and n.endswith(".yaml"))
    carrying = 0
    for name in names:
        with open(os.path.join(_CATALOGS, lang, name), encoding="utf-8") as fh:
            text = fh.read()
        has_codings = f"id: {composite.BURNER_HUNDREDS_ID}\n" in text and f"id: {composite.BURNER_UNITS_ID}\n" in text
        has_sensor = f"id: {composite.BURNER_HOURS_ID}\n" in text
        assert has_sensor == has_codings, name
        if has_sensor:
            carrying += 1
            section = re.search(r"^sensor:\n((?:(?:  .*)?\n)+)", text, re.MULTILINE).group(1)
            first = section.split("\n  - platform:", 2)[1]
            assert f"id: {composite.BURNER_HOURS_ID}" in first, name
            assert len(re.findall(r"^sensor:", text, re.MULTILINE)) == 1, name
    assert carrying == 20
