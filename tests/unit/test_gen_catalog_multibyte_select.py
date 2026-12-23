"""Regression tests for the multi-byte writable-enum (select) fix in
``scripts/gen_catalog.py``.

Before the fix, ``emit_entity()`` emitted a ``select`` only for **1-byte**
writable enums (``length == 1``); a 2-byte writable enum fell through to the
``number`` branch and lost its Home Assistant dropdown (degrading to a pinned
``0/0/1`` placeholder when it had no borders). The vitohome ``select`` platform
(``components/vitohome/select.py``) accepts ``length`` 1-2
(``validate_length_in(1, 2)``) and ``vito_select.cpp`` encodes / reads back the
configured width, so a 2-byte enum can and should be a ``select``.

These tests feed ``emit_entity()`` a structurally-typed stand-in
(``types.SimpleNamespace``) instead of a fixture row, so they exercise the
function's attribute contract directly without needing the binary Vitosoft
export. The stand-in sets *every* attribute ``emit_entity()`` may read on any
branch, so attribute access never raises regardless of the path taken.

Run::

    python -m pytest tests/unit/test_gen_catalog_multibyte_select.py -q
"""

import os
import sys
from types import SimpleNamespace

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SCRIPTS = os.path.join(_REPO_ROOT, "scripts")
for _p in (_SCRIPTS, _REPO_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from vitocatalog.constants import COMMAND_STATE_ADDR, MAX_P300_READ_LENGTH  # noqa: E402
from vitocatalog.emitter import emit_entity  # noqa: E402
from vitocatalog.special import _error_history_entries, _error_history_lines  # noqa: E402


def _enum_value(raw, label):
    """Stand-in for ``gen_catalog.EventValue`` carrying the fields that
    ``_enum_options()`` / ``_unit_for()`` read."""
    return SimpleNamespace(
        enum_address_value=raw,
        enum_replace_value=label,
        name=label,
        description="",
        unit="",
        lower="",
        upper="",
        stepping="",
    )


def _event(**overrides):
    """Stand-in for ``gen_catalog.Event`` with every attribute ``emit_entity()``
    may touch on any branch. ``conversion=""`` deterministically routes through
    ``CONVERSION_MAP``'s default (raw ``noconv``); the tests assert nothing
    about the resulting NOTE line."""
    base = {
        "id": "1",
        "state_address": None,
        "name": "Test Enum",
        "address": 0x2500,
        "conversion": "",
        "access_type": 3,  # read+write (Vitosoft Type 3); 2 is WRITE-ONLY
        "block_length": 0,
        "byte_length": 2,
        "byte_position": 0,
        "bit_length": 0,
        "bit_position": 0,
        "lower": "",
        "upper": "",
        "stepping": "",
        "enum_type": True,
        "unit": "",
        "tech": "test_enum",
        "token": "Test~0x2500",
        "fc_read": "",  # "" -> reachable
        "fc_write": "",  # "" -> writable (trusted to access_type)
        "conv_factor": None,
        "conv_offset": None,
        "block_factor": None,
        "values": [],
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_two_byte_writable_enum_emits_select():
    # Non-boolean labels: a semantic on/off pair would (correctly) become a
    # switch since the boolean-pair heuristic; "Stufe 1/2" is a choice and
    # must keep exercising the select branch this file guards.
    ev = _event(
        byte_length=2,
        values=[_enum_value(0x0000, "Stufe 1"), _enum_value(0x0100, "Stufe 2")],
    )
    platform, lines = emit_entity(ev, "full")
    body = "\n".join(lines)
    assert platform == "select"
    assert "  length: 2" in body
    # Option keys are zero-padded to the field width (2 bytes -> 4 hex digits).
    assert "    0x0000: " in body
    assert "    0x0100: " in body


def test_two_byte_boolean_enum_emits_switch():
    # The switch twin: an EIN/AUS pair on a 2-byte field emits a switch with
    # the same width handling (values zero-padded to 4 hex digits when
    # non-default).
    ev = _event(
        byte_length=2,
        values=[_enum_value(0x0000, "AUS"), _enum_value(0x0100, "EIN")],
    )
    platform, lines = emit_entity(ev, "full")
    body = "\n".join(lines)
    assert platform == "switch"
    assert "  length: 2" in body
    assert "on_value: 0x0100" in body
    assert "off_value: 0x0000" in body


def test_one_byte_writable_enum_unchanged_format():
    ev = _event(
        byte_length=1,
        values=[_enum_value(0x00, "Standby"), _enum_value(0x02, "Heizen")],
    )
    platform, lines = emit_entity(ev, "full")
    body = "\n".join(lines)
    assert platform == "select"
    assert "  length: 1" in body
    # 1-byte output stays byte-for-byte identical to the old `0x{v:02X}` format
    # (2 * length == 2), so existing 1-byte selects are unaffected.
    assert "    0x00: " in body
    assert "    0x02: " in body


def test_two_byte_value_overflow_falls_through_to_number():
    # A value that does not fit 2 bytes must NOT be emitted as a select
    # (select.py's _validate_options would reject it); it degrades to a number.
    ev = _event(
        byte_length=2,
        values=[_enum_value(0x10000, "TooBig")],
        lower="0",
        upper="100",
        stepping="1",
    )
    platform, _lines = emit_entity(ev, "full")
    assert platform == "number"


def test_two_byte_value_overflow_without_borders_is_read_only():
    # The same enum without borders: a number has no range to offer, so the
    # datapoint is read-only (see test_gen_catalog_borderless.py).
    ev = _event(
        byte_length=2,
        values=[_enum_value(0x10000, "TooBig")],
    )
    platform, _lines = emit_entity(ev, "full")
    assert platform == "text_sensor"


def test_ecnsys_90_byte_block_expands_to_ten_system_slots():
    # The Vitotronic SYSTEM history: one 90-byte ecnsysEventType~Error block
    # -> ten 9-byte slots at base+i*9, slot 1 = "Letzter Fehler" (enabled),
    # later slots disabled. Mirrors vcontrold getError0..9 and the
    # hardware-confirmed VScotHO1_72 layout at 0x7507.
    ev = _event(byte_length=90, values=[])
    ev.address = 0x7507
    ev.tech = ev.token = ev.name = "ecnsysEventType~Error"
    entries = _error_history_entries(ev)
    assert len(entries) == 10
    assert entries[0]["address"] == 0x7507 and entries[0]["name"] == "Letzter Fehler"
    assert entries[0]["disabled"] is False and entries[0]["system"] is True
    assert entries[1]["address"] == 0x7510 and entries[1]["disabled"] is True
    assert entries[9]["address"] == 0x7507 + 81


def test_fehlerhis_fa_slots_are_gfa_without_codes():
    # FehlerHisFA* is the Feuerungsautomat archive: different subsystem,
    # different code space -> GFA naming, disabled, and system=False so
    # _error_history_lines never attaches the Vitotronic codes map.
    ev = _event(byte_length=9, values=[])
    ev.address = 0x7590
    ev.tech = ev.token = ev.name = "FehlerHisFA01"
    entries = _error_history_entries(ev)
    assert len(entries) == 1
    e = entries[0]
    assert e["name"] == "GFA Fehler 01" and e["disabled"] is True and e["system"] is False
    lines = "\n".join(_error_history_lines(e, "gfa_fehler_01", {0x38: "Kesselsensor"}, "vd300"))
    assert "codes:" not in lines
    assert "disabled_by_default: true" in lines


def test_single_system_slot_stays_letzter_fehler():
    # The mini-fixture / address-fallback path: a single sub-90-byte system
    # event emits one enabled "Letzter Fehler" slot at its own address.
    ev = _event(byte_length=9, values=[])
    ev.address = 0x7507
    ev.tech = ev.token = ev.name = "Error_Time"
    entries = _error_history_entries(ev)
    assert len(entries) == 1
    assert entries[0]["name"] == "Letzter Fehler" and entries[0]["system"] is True


# --- Audit SS4.2: interior (offset) fields on the writable branches ----------
# The block-base alignment (use_block_extract) was once applied to addr_line
# for ALL branches while only the sensor branch emitted byte_offset, so an
# interior select/switch/number/enum read the block base with the field
# length -- the wrong bytes. select/switch now emit the two-address block
# form (state_address = block base + byte_offset; address = the field's own
# write register); number and the read-only enum revert to the interior
# address with the P300-may-NAK caveat. Since the device was shown to write its
# whole datapoint, a writable interior field is emitted in BLOCK MODE: address =
# block base, length = block, byte_offset = field, no state_address -- the
# component writes a whole-block read-modify-write. Never the interior address.


def test_interior_writable_enum_is_a_block_mode_select():
    # 0x7661 is exactly the address the design notes record as NAKing on P300.
    # A writable field at BytePosition > 0 has no declared write address: it is
    # written as the whole block at the base, never at an invented register.
    ev = _event(
        address=0x7660,
        block_length=2,
        byte_length=1,
        byte_position=1,
        values=[_enum_value(0x00, "Aus"), _enum_value(0x02, "Heizen")],
    )
    platform, lines = emit_entity(ev, "full")
    body = "\n".join(lines)
    assert platform == "select"
    assert "address: 0x7660" in body  # the block base
    assert "0x7661" not in body  # never the fabricated interior address
    assert "length: 2" in body
    assert "byte_offset: 1" in body
    assert "state_address" not in body
    assert "read-modify-write of the whole 2-byte block" in body


def test_interior_writable_enum_with_a_read_only_sibling_is_demoted():
    ev = _event(
        address=0x7660,
        block_length=2,
        byte_length=1,
        byte_position=1,
        values=[_enum_value(0x00, "Aus"), _enum_value(0x02, "Heizen")],
    )
    platform, lines = emit_entity(ev, "full", ro_blocks=frozenset({(0x7660, "")}))
    body = "\n".join(lines)
    assert platform == "text_sensor"
    assert "0x7661" not in body
    assert "demoted to read-only" in body


def test_interior_boolean_pair_is_a_block_mode_switch():
    ev = _event(
        address=0x7660,
        block_length=4,
        byte_length=1,
        byte_position=2,
        values=[_enum_value(0x00, "AUS"), _enum_value(0x01, "EIN")],
    )
    platform, lines = emit_entity(ev, "full")
    body = "\n".join(lines)
    assert platform == "switch"
    assert "address: 0x7660" in body
    assert "0x7662" not in body
    assert "state_address" not in body
    assert "length: 4" in body
    assert "byte_offset: 2" in body


def test_interior_multibyte_enum_field_emits_byte_length():
    ev = _event(
        address=0x7660,
        block_length=6,
        byte_length=2,
        byte_position=4,
        values=[_enum_value(0x0000, "Stufe 1"), _enum_value(0x0100, "Stufe 2")],
    )
    platform, lines = emit_entity(ev, "full")
    body = "\n".join(lines)
    assert platform == "select"  # block mode
    assert "address: 0x7660" in body
    assert "0x7664" not in body
    assert "length: 6" in body
    assert "byte_offset: 4" in body
    assert "byte_length: 2" in body
    # Option keys stay padded to the FIELD width, not the block read.
    assert "    0x0000: " in body


def test_command_state_mapping_at_offset_zero_keeps_the_split():
    # COMMAND_STATE_ADDR gives a real, declared state address for a writable
    # command register. That split is legitimate and survives -- but only at
    # BytePosition 0. (No datapoint in the export combines the two; verified.)
    addr = next(iter(COMMAND_STATE_ADDR))
    ev = _event(
        address=addr,
        state_address=COMMAND_STATE_ADDR[addr],
        block_length=1,
        byte_length=1,
        byte_position=0,
        values=[_enum_value(0x00, "Aus"), _enum_value(0x02, "Heizen")],
    )
    platform, lines = emit_entity(ev, "full")
    body = "\n".join(lines)
    assert platform == "select"
    assert f"address: 0x{addr:04X}" in body
    assert f"state_address: 0x{COMMAND_STATE_ADDR[addr]:04X}" in body
    assert "P300 may NAK" not in body


def test_command_state_mapping_at_nonzero_offset_is_still_demoted():
    addr = next(iter(COMMAND_STATE_ADDR))
    ev = _event(
        address=addr,
        state_address=COMMAND_STATE_ADDR[addr],
        block_length=2,
        byte_length=1,
        byte_position=1,
        values=[_enum_value(0x00, "Aus"), _enum_value(0x02, "Heizen")],
    )
    platform, lines = emit_entity(ev, "full")
    body = "\n".join(lines)
    assert platform == "text_sensor"
    assert f"address: 0x{addr:04X}" in body
    assert f"0x{addr + 1:04X}" not in body


def test_interior_writable_number_is_a_block_mode_number():
    # The pump-speed shape (Neptun * Drehzahl): a writable 1-byte numeric at
    # byte 1 of a 2-byte block. 0x7952 is not a declared address for this
    # datapoint, so the field is written as the whole block at 0x7951.
    ev = _event(
        address=0x7951,
        block_length=2,
        byte_length=1,
        byte_position=1,
        values=[],
        enum_type=False,
        lower="0",
        upper="100",
        stepping="1",
    )
    platform, lines = emit_entity(ev, "full")
    body = "\n".join(lines)
    assert platform == "number"
    assert "address: 0x7951" in body
    assert "0x7952" not in body
    assert "length: 2" in body
    assert "byte_offset: 1" in body
    assert "state_address" not in body
    assert "P300 may NAK" not in body


def test_interior_multibyte_number_field_emits_byte_length():
    ev = _event(
        address=0x1189,
        block_length=6,
        byte_length=2,
        byte_position=4,
        values=[],
        enum_type=False,
        lower="0",
        upper="100",
        stepping="1",
    )
    platform, lines = emit_entity(ev, "full")
    body = "\n".join(lines)
    assert platform == "number"  # block mode
    assert "address: 0x1189" in body
    assert "0x118D" not in body
    assert "length: 6" in body
    assert "byte_offset: 4" in body
    assert "byte_length: 2" in body


def test_interior_field_in_oversize_block_is_a_comment_not_an_invented_address():
    ev = _event(
        address=0x7660,
        block_length=MAX_P300_READ_LENGTH + 5,
        byte_length=1,
        byte_position=40,
        values=[],
        enum_type=False,
    )
    platform, lines = emit_entity(ev, "full")
    body = "\n".join(lines)
    assert platform == "comment"
    assert "cannot be expressed as an aligned block read" in body
    assert "0x7688" not in body  # 0x7660 + 40


def test_interior_readonly_enum_emits_block_extraction():
    # Read-only: the block base IS the read address -- no write side, no
    # state_address. The AktuelleBetriebsart shape: byte 1 of the 22-byte
    # 0x2500 block.
    ev = _event(
        address=0x2500,
        access_type=1,  # read-only
        block_length=22,
        byte_length=1,
        byte_position=1,
        values=[_enum_value(0x00, "Aus"), _enum_value(0x02, "Heizen")],
    )
    platform, lines = emit_entity(ev, "full")
    body = "\n".join(lines)
    assert platform == "text_sensor"
    assert "type: enum" in body
    assert "address: 0x2500" in body  # the block base, plain
    assert "state_address" not in body
    assert "length: 22" in body
    assert "byte_offset: 1" in body
    assert "byte_length" not in body  # enum_len 1 -> component default
    assert "P300 may NAK" not in body


def test_interior_readonly_enum_in_oversize_block_is_a_comment():
    ev = _event(
        address=0x7660,
        access_type=1,
        block_length=MAX_P300_READ_LENGTH + 5,
        byte_length=1,
        byte_position=40,
        values=[_enum_value(0x00, "Aus"), _enum_value(0x02, "Heizen")],
    )
    platform, lines = emit_entity(ev, "full")
    body = "\n".join(lines)
    assert platform == "comment"
    assert "cannot be expressed as an aligned block read" in body
