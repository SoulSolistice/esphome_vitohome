"""Heat-pump reads: whole blocks, sensor status, energy.

A field at the start of a wider block is read with the whole block.

Vitosoft requests the BlockLength. WO1C heat pumps answer nothing shorter at
their 3-byte sensor blocks (openv/openv#480, philippoo66/optolink-splitter#44).

    python -m pytest tests/unit/test_gen_catalog_whole_block.py -q
"""

import os
import sys

import pytest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SCRIPTS = os.path.join(_REPO_ROOT, "scripts")
for _p in (_SCRIPTS, _REPO_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from vitocatalog import confirmed  # noqa: E402
from vitocatalog.constants import MAX_P300_READ_LENGTH, PROTO_GWG, PROTO_P300  # noqa: E402
from vitocatalog.emitter import build_entity_spec  # noqa: E402
from vitocatalog.models import Event, EventValue  # noqa: E402
from vitocatalog.transforms import _is_sensor_status  # noqa: E402

CATALOGS = os.path.join(_REPO_ROOT, "example", "catalogs")


def _ev(options=(), **over):
    """WPR3_Aussentemperatur-shaped: 2 bytes at the start of a 3-byte block."""
    kw = {
        "id": "t",
        "name": "Aussentemperatur",
        "tech": "WPR3_Aussentemperatur",
        "address": 0x01C1,
        "conversion": "Div10",
        "access_type": 1,
        "block_length": 3,
        "byte_length": 2,
        "byte_position": 0,
        "bit_length": 0,
        "bit_position": 0,
        "unit": "°C",
        "fc_read": "Virtual_READ",
    }
    kw.update(over)
    ev = Event(**kw)
    ev.values = [EventValue(enum_address_value=v, description=label) for v, label in options]
    return ev


def _shape(ev, protocol=PROTO_P300):
    spec = build_entity_spec(ev, "full", protocol)
    return spec.platform, spec.length, spec.byte_offset, spec.byte_length


STATES = ((0, "Aus"), (1, "Heizen"), (2, "Abtauen"))


@pytest.mark.parametrize(
    ("over", "options", "expected"),
    [
        ({}, (), ("sensor", 3, 0, 2)),
        ({"block_length": 2, "byte_length": 1, "conversion": "NoConversion"}, (), ("sensor", 2, 0, None)),
        ({"block_length": 8, "byte_length": 1, "conversion": "NoConversion"}, STATES, ("text_sensor", 8, 0, None)),
        ({"block_length": 4, "byte_length": 1, "conversion": "NoConversion", "bit_length": 4}, (), ("sensor", 4, 0, None)),
        ({"block_length": 16, "byte_length": 7, "conversion": "HexByte2AsciiByte"}, (), ("text_sensor", 16, 0, 7)),
    ],
)
def test_the_whole_block_is_read(over, options, expected):
    assert _shape(_ev(options, **over)) == expected


def test_a_field_that_fills_its_block_is_read_plainly():
    assert _shape(_ev(block_length=2)) == ("sensor", 2, None, None)


def test_a_block_beyond_one_telegram_keeps_the_field():
    assert _shape(_ev(block_length=MAX_P300_READ_LENGTH + 1)) == ("sensor", 2, None, None)


def test_a_big_endian_value_keeps_the_field():
    # KS_Karte_GasKennziffer~0x1060: the component extracts little-endian only.
    assert _shape(_ev(block_length=16, conversion="RotateBytes")) == ("sensor", 2, None, None)


def test_gwg_keeps_the_field():
    assert _shape(_ev(address=0x42), PROTO_GWG) == ("sensor", 2, None, None)


def test_a_procedure_answer_keeps_the_field():
    # Teilnehmerliste_LON_*: declared 6 bytes, the unit answers 5.
    ev = _ev(address=0xA010, block_length=6, fc_read="Remote_Procedure_Call", prefix_read="00")
    assert _shape(ev) == ("sensor", 2, None, None)


def test_the_sensor_status_row_is_recognised():
    nibble = {"byte_position": 2, "byte_length": 1, "bit_position": 20, "bit_length": 4, "conversion": "NoConversion"}
    byte = {**nibble, "bit_position": 0, "bit_length": 0}
    states = [(0, "SENSOR OK"), (1, "SENSOR SCHLUSS"), (2, "SENSOR BRUCH"), (6, "NICHT VORHANDEN")]
    assert _is_sensor_status(_ev(states, **nibble))
    assert _is_sensor_status(_ev(states, **byte))
    assert _is_sensor_status(_ev([(0, "vorhanden"), (1, "nicht vorhanden")], **byte))
    assert not _is_sensor_status(_ev(states, **{**nibble, "bit_position": 16}))
    # A valve's state and a flag say nothing about the value in front.
    assert not _is_sensor_status(_ev([(0, "ZU"), (1, "Vorwaermen")], **nibble))
    assert not _is_sensor_status(_ev([(0, "0: Nein"), (1, "1: Ja")], **byte))
    assert not _is_sensor_status(_ev())


def _entity(tech, stem="cu401b_s"):
    with open(os.path.join(CATALOGS, "en", f"{stem}.yaml"), encoding="utf-8") as fh:
        return next(b for b in fh.read().split("\n\n") if f"\n    id: {tech}\n" in b)


def test_heat_pump_sensors_carry_their_status_byte():
    text = _entity("WPR3_Aussentemperatur")
    assert "length: 3\n    byte_offset: 0\n    byte_length: 2\n    status_offset: 2\n" in text
    # Inside a wider block, and behind a value of one byte.
    assert "length: 32\n    byte_offset: 22\n    byte_length: 2\n    status_offset: 24\n" in _entity(
        "NRP_Temperaturwert_AGTS", "v200co1x"
    )
    assert "status_offset: 1\n" in _entity("WPR3_Ventilstellung_EEV1")
    # No status row in the export: the block is read, the byte not judged.
    assert "status_offset" not in _entity("VH_WPR_0E03_Sauggastemperatur_Verdichter")


@pytest.mark.parametrize("tech", ["WPR_WO1H_Energie_Verdichter1_1640", "WPR_WO1H_Energie_Verdichter1_1660", "WPR3_1645"])
def test_heat_pump_energy_is_scaled(tech):
    text = _entity(tech)
    assert "- multiply: 0.1" in text
    assert 'unit_of_measurement: "kWh"' in text
    assert "state_class: total\n" in text


def test_the_weekly_energy_is_one_call():
    for tech, offset in (("Waerme_Heizen", 4), ("Strom_Heizen", 6), ("Waerme_WW", 8), ("Strom_WW", 10)):
        text = _entity(f"VH_WPR_B800_{tech}")
        assert "address: 0xB800\n    access: rpc" in text
        assert "prefix: [0x02, 0x06]" in text
        assert f"length: 16\n    byte_offset: {offset}\n    byte_length: 2\n" in text


def test_a_bit_with_only_an_off_option_is_a_switch():
    # WPR3_WW_Einmal~0xB020: a select with the one option "Aus" could not start it.
    bit = {"block_length": 1, "byte_length": 1, "bit_position": 6, "bit_length": 1, "conversion": "NoConversion"}
    ev = _ev(((0, "Aus"),), address=0xB020, access_type=3, fc_write="Virtual_WRITE", unit="", **bit)
    spec = build_entity_spec(ev, "full", PROTO_P300)
    assert (spec.platform, spec.bit_mask, spec.on_value, spec.off_value) == ("switch", 0x02, 1, 0)
    # A read-only bit stays what it was, and so does a wider field.
    assert build_entity_spec(_ev(((0, "Aus"),), **bit), "full", PROTO_P300).platform == "binary_sensor"
    wide = _ev(((0, "Aus"),), access_type=3, fc_write="Virtual_WRITE", **{**bit, "bit_length": 2})
    assert build_entity_spec(wide, "full", PROTO_P300).platform == "select"


def test_a_changed_unit_wins_over_the_value_rows():
    ev = _ev(unit="kW")
    ev.values = [EventValue(unit="kW")]
    finding = confirmed.parse(
        {
            "finding": [
                {
                    "tech": ev.tech,
                    "action": "change",
                    "devices": ["D"],
                    "checked": "read",
                    "what": "an energy",
                    "unit": "u",
                    "source": "s",
                    "set": {"unit": "kWh"},
                }
            ]
        }
    )
    (out,) = confirmed.apply([ev], "D", finding, None)
    assert build_entity_spec(out, "full", PROTO_P300).unit == "kWh"
    assert ev.values[0].unit == "kW"  # the shared export row is untouched


def test_no_energy_is_a_measurement():
    # Home Assistant takes `total` and `total_increasing` for an energy.
    for stem in ("cu401b_s", "vitovalor", "vscotho1_72"):
        with open(os.path.join(CATALOGS, "en", f"{stem}.yaml"), encoding="utf-8") as fh:
            for block in fh.read().split("\n\n"):
                if "device_class: energy\n" in block:
                    assert "state_class: measurement" not in block, block
