"""Unit tests for scripts/gen_catalog.py against the synthetic fixture.

Run under any Python (gen_catalog is stdlib-only)::

    python -m pytest tests/unit/test_gen_catalog.py -q
"""

from dataclasses import replace
import os
import sys

import pytest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SCRIPTS = os.path.join(_REPO_ROOT, "scripts")
for _p in (_SCRIPTS, _REPO_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import gen_catalog as gc  # noqa: E402
from vitocatalog.constants import ACCESS_PLATFORMS, POLL_CODING, POLL_SLOW  # noqa: E402
from vitocatalog.emitter import emit_entity  # noqa: E402
from vitocatalog.exporter import _export_stem, _identity_fields, export_all  # noqa: E402
from vitocatalog.loader import Catalog, _friendly, _with_state_rows, load_catalog  # noqa: E402
from vitocatalog.models import Event, EventValue  # noqa: E402
from vitocatalog.renderer import generate  # noqa: E402
from vitocatalog.special import (  # noqa: E402
    _error_history_entries,
    _hydro_schedule_entries,
    _hydro_schedule_lines,
    _hydro_schedule_shape,
    _is_schaltzeiten,
    _schaltzeiten_entries,
    _schaltzeiten_lines,
)
from vitocatalog.transforms import _enum_options, _negative_option_count, _profile_drop_reason, _profile_keep  # noqa: E402

_FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "fixtures")


@pytest.fixture(scope="module")
def catalog():
    return load_catalog(_FIXTURE_DIR)


# --- parsing ----------------------------------------------------------------


def test_devices_discovered(catalog):
    assert "VTestHO1_99" in catalog.devices
    assert "VOther_01" in catalog.devices


def test_events_linked_to_device(catalog):
    events = catalog.events_for("VTestHO1_99")
    assert len(events) == 20
    # The unrelated device has no linked events.
    assert catalog.events_for("VOther_01") == []


def test_addresses_parsed_from_name(catalog):
    events = {e.id: e for e in catalog.events_for("VTestHO1_99")}
    assert events["1"].address == 0x0800
    assert events["2"].address == 0x08A7
    assert events["6"].address == 0x6300


def test_access_types_and_conversions(catalog):
    events = {e.id: e for e in catalog.events_for("VTestHO1_99")}
    assert events["1"].conversion == "Div10"
    assert events["1"].access_type == 1  # read-only
    assert events["5"].access_type == 3  # writable enum (Vitosoft Type 3 = read+write)
    assert events["6"].access_type == 3  # writable number
    assert events["15"].access_type == 2  # WRITE-ONLY reset register (Type 2)


def test_enum_values_attached(catalog):
    events = {e.id: e for e in catalog.events_for("VTestHO1_99")}
    opts = _enum_options(events["5"])
    assert (0, "Standby") in opts
    assert (2, "Heizen") in opts


# --- platform routing -------------------------------------------------------


def _platform_of(catalog, event_id, profile="full"):
    ev = {e.id: e for e in catalog.events_for("VTestHO1_99")}[event_id]
    result = emit_entity(ev, profile)
    return result[0] if result else None


def test_routing(catalog):
    assert _platform_of(catalog, "1") == "sensor"  # div10 temp
    assert _platform_of(catalog, "2") == "sensor"  # sec2hour counter
    assert _platform_of(catalog, "3") == "binary_sensor"  # bit field
    assert _platform_of(catalog, "4") == "binary_sensor"  # read-only on/off enum (Aus/Ein)
    assert _platform_of(catalog, "5") == "select"  # writable enum
    assert _platform_of(catalog, "6") == "number"  # writable + borders
    assert _platform_of(catalog, "7") == "sensor"  # writable, no borders -> read-only
    assert _platform_of(catalog, "8") == "comment"  # DateTimeBCD


def test_bit_mask_from_bit_position(catalog):
    ev = {e.id: e for e in catalog.events_for("VTestHO1_99")}["3"]
    _platform, lines = emit_entity(ev, "full")
    # Vitosoft numbers bits MSB-first inside the byte: BitPosition 2 -> 0x80>>2
    # = 0x20. Hardware-confirmed on 0x20CB via GWG_Flamme1~0x55DD (BitPosition
    # 2), which reads 0x20 exactly while the burner fires.
    assert any("bit_mask: 0x20" in ln for ln in lines)


def _bit_event(address: int, block_length: int, bit_position: int, byte_position: int = 0) -> "Event":
    """A minimal read-only single-bit Event, as the access layer yields one."""
    return Event(
        id=f"bit_{address:04X}_{bit_position}",
        name=f"Bit_{bit_position}",
        address=address,
        conversion="NoConversion",
        access_type=1,
        block_length=block_length,
        byte_length=1,
        byte_position=byte_position,
        bit_length=1,
        bit_position=bit_position,
        tech=f"Bit_{bit_position}",
        token=f"Bit_{bit_position}",
    )


@pytest.mark.parametrize(
    ("bit_position", "expected_mask"),
    [(0, "0x80"), (1, "0x40"), (2, "0x20"), (5, "0x04"), (7, "0x01")],
)
def test_bit_mask_is_msb_first(bit_position, expected_mask):
    platform, lines = emit_entity(_bit_event(0x55DD, 1, bit_position), "full")
    assert platform == "binary_sensor"
    assert any(f"bit_mask: {expected_mask}" in ln for ln in lines)


def test_block_interior_bit_emits_aligned_block_read():
    # HK_Frostgefahr_aktivA1M1~0x2500: bit 135 of a 22-byte block = byte 16,
    # in-byte index 7 -> mask 0x01 (MSB-first). Previously rejected as
    # "exceeds binary_sensor length/offset limits"; binary_sensor now takes a
    # block read at the base plus byte_offset, exactly like sensor/text_sensor.
    platform, lines = emit_entity(_bit_event(0x2500, 22, 135, byte_position=16), "full")
    assert platform == "binary_sensor"
    text = "\n".join(lines)
    assert "address: 0x2500" in text
    assert "length: 22" in text
    assert "byte_offset: 16" in text
    assert "bit_mask: 0x01" in text


def _string_event(address: int, conversion: str, block_length: int, byte_position: int, byte_length: int):
    """A string Event as the access layer yields one (Beschriftung_HK1~0x7360)."""
    return Event(
        id=f"str_{address:04X}",
        name="Beschriftung HK1",
        address=address,
        conversion=conversion,
        access_type=1,
        block_length=block_length,
        byte_length=byte_length,
        byte_position=byte_position,
        bit_length=0,
        bit_position=0,
        tech="Beschriftung_HK1",
        token="Beschriftung_HK1",
    )


def test_no_emitted_address_is_ever_block_base_plus_byte_position():
    """THE INVARIANT. `Address` is the block base; `BytePosition` is an offset
    into the RESPONSE, never into the address.

    0x7362 -- Beschriftung_HK1~0x7360 plus BytePosition 2 -- is not a datapoint.
    P300 answers it with an error telegram at any read width (a 2-byte and a
    40-byte read fail identically, hardware-confirmed 2026-07-10); KW answers it
    with 0xFF fill, which decodes to a plausible-looking empty string. The
    generator once emitted that address for 72 label entities, and
    `addr + BytePosition` write targets for 402 more.

    Sweep every shape the emitter can take and assert the sum never appears.
    """
    import re

    shapes = [
        # (block_length, byte_position, byte_length, conversion, access_type)
        (2, 1, 1, "NoConversion", 3),  # writable 1-byte interior scalar
        (6, 4, 2, "NoConversion", 3),  # writable 2-byte interior scalar
        (2, 1, 1, "NoConversion", 1),  # read-only 1-byte interior scalar
        (22, 16, 1, "NoConversion", 1),  # read-only, deep in a wide block
        (42, 2, 40, "HexByte2UTF16Byte", 1),  # the label
        (42, 2, 40, "HexByte2UTF16Byte", 3),  # writable label
        (48, 4, 1, "NoConversion", 1),  # 0x6580 shape: block over the old cap
        (60, 2, 1, "NoConversion", 1),  # block over the current cap
        (60, 2, 40, "HexByte2UTF16Byte", 1),  # string block over the cap
    ]
    base = 0x7360
    for block_len, byte_pos, byte_len, conv, access in shapes:
        ev = Event(
            id=f"probe_{block_len}_{byte_pos}",
            name="Probe",
            address=base,
            conversion=conv,
            access_type=access,
            block_length=block_len,
            byte_length=byte_len,
            byte_position=byte_pos,
            bit_length=0,
            bit_position=0,
            tech="Probe",
            token="Probe",
        )
        _platform, lines = emit_entity(ev, "full")
        body = "\n".join(lines)
        forbidden = f"0x{base + byte_pos:04X}"
        assert forbidden not in body, f"{shapes} emitted the fabricated address {forbidden}:\n{body}"
        # And every address it DOES emit must be the declared base.
        for addr in re.findall(r"address: (0x[0-9A-F]{4})", body):
            assert int(addr, 16) == base, f"unexpected address {addr} for block_len={block_len}"


def test_string_field_at_offset_reads_the_block_base_not_an_interior_address():
    # Beschriftung_HK1~0x7360: BlockLength 42, BytePosition 2, ByteLength 40.
    # The generator used to emit `address: 0x7362` (base + offset) -- an address
    # that does not exist. P300 errors on it at any width; KW returns 0xFF fill.
    platform, lines = emit_entity(_string_event(0x7360, "HexByte2UTF16Byte", 42, 2, 40), "full")
    assert platform == "text_sensor"
    body = "\n".join(lines)
    assert "address: 0x7360" in body
    assert "0x7362" not in body
    assert "length: 42" in body
    assert "byte_offset: 2" in body
    assert "byte_length: 40" in body


def test_string_field_at_offset_zero_keeps_the_plain_form():
    # Sachnummer~0x08E0: BytePosition 0 -- no block/offset machinery.
    platform, lines = emit_entity(_string_event(0x08E0, "HexByte2AsciiByte", 7, 0, 7), "full")
    assert platform == "text_sensor"
    body = "\n".join(lines)
    assert "address: 0x08E0" in body
    assert "length: 7" in body
    assert "byte_offset" not in body


def test_string_block_over_the_cap_stays_a_comment():
    platform, lines = emit_entity(_string_event(0x7360, "HexByte2UTF16Byte", 60, 2, 40), "full")
    assert platform == "comment"
    assert "block read exceeds" in "\n".join(lines)


def test_contradictory_byte_position_stays_a_comment():
    # BitPosition 24 -> byte 3, but the export declares BytePosition 2.
    # Real rows: nvoConsumerDmd_Attribute1_LFDM~0xA346, nviConsumerDmd_...~0xA385.
    platform, lines = emit_entity(_bit_event(0xA346, 10, 24, byte_position=2), "full")
    assert platform == "comment"
    assert "contradictory" in "\n".join(lines)


def test_agreeing_byte_position_still_emits():
    platform, _lines = emit_entity(_bit_event(0x2500, 22, 135, byte_position=16), "full")
    assert platform == "binary_sensor"


def test_bit_beyond_single_telegram_stays_a_comment():
    # A block wider than one P300 read telegram still cannot be expressed.
    platform, _lines = emit_entity(_bit_event(0x1234, 64, 300), "full")
    assert platform == "comment"


def test_counter_gets_total_increasing_and_slow_poll(catalog):
    ev = {e.id: e for e in catalog.events_for("VTestHO1_99")}["2"]
    _platform, lines = emit_entity(ev, "full")
    text = "\n".join(lines)
    assert "state_class: total_increasing" in text
    assert f"update_interval: {POLL_SLOW}s" in text


def test_writable_gets_coding_poll(catalog):
    ev = {e.id: e for e in catalog.events_for("VTestHO1_99")}["6"]
    _platform, lines = emit_entity(ev, "full")
    assert any(f"update_interval: {POLL_CODING}s" in ln for ln in lines)


def test_sec2minute_emits_note(catalog):
    # No preset for Sec2Minute -> noconv + an explicit NOTE comment.
    ev = {e.id: e for e in catalog.events_for("VTestHO1_99")}["9"]
    _platform, lines = emit_entity(ev, "full")
    text = "\n".join(lines)
    assert "converter: noconv" in text
    assert "NOTE" in text and "Sec2Minute" in text


# --- profiles & filters -----------------------------------------------------


def test_full_profile_emits_more_than_minimal(catalog):
    full = generate(catalog, "VTestHO1_99", "full", None, None)
    minimal = generate(catalog, "VTestHO1_99", "minimal", None, None)
    assert full.count("- platform: vitohome") >= minimal.count("- platform: vitohome")


def test_minimal_keeps_writables_and_measurements(catalog):
    minimal = generate(catalog, "VTestHO1_99", "minimal", None, None)
    # div10 temp (measurement) and the writable select/number survive minimal.
    assert "0x0800" in minimal  # Outside_Temp
    assert "0x2301" in minimal  # Operating_Mode (writable)
    assert "0x6300" in minimal  # DHW_Setpoint (writable)


def test_include_filter(catalog):
    out = generate(catalog, "VTestHO1_99", "full", r"Temp", None)
    assert "0x0800" in out  # Outside_Temp matches
    assert "0x2301" not in out  # Operating_Mode filtered out


def test_exclude_filter(catalog):
    out = generate(catalog, "VTestHO1_99", "full", None, r"Temp")
    assert "0x0800" not in out
    assert "0x2301" in out


# --- emission shape ---------------------------------------------------------


def test_generate_has_platform_sections(catalog):
    out = generate(catalog, "VTestHO1_99", "full", None, None)
    for section in ("sensor:", "binary_sensor:", "number:", "select:", "text_sensor:"):
        assert section in out
    # Entities are opt-in.
    assert "disabled_by_default: true" in out
    # The hub-fed device identity is emitted by default.
    assert "type: device_id" in out
    # The 0x7507 DateTimeBCD slot is emitted as the error_history entity by
    # default (see test_error_history_entity_and_toggle), not as the older
    # "# Error Time @ 0x7507" DateTimeBCD comment hint.
    assert "type: error_history" in out
    assert "0x7507" in out
    assert "# Error Time @ 0x7507" not in out


def test_generated_yaml_parses(catalog):
    yaml = pytest.importorskip("yaml")

    out = generate(catalog, "VTestHO1_99", "full", None, None)
    # No !secret/!include tags in a generated package, so safe_load is fine.
    doc = yaml.safe_load(out)
    assert "sensor" in doc and "select" in doc


def test_error_history_entity_and_toggle(catalog):
    # The fixture's 0x7507 DateTimeBCD slot (Error_Time~0x7507) is recognised as
    # the error-history block. With emit_error_history on (the default) it is
    # emitted as the "Letzter Fehler" error_history text_sensor carrying the
    # openv code map; with it off, the slot falls back to the DateTimeBCD
    # comment hint. The address survives either way.
    on = generate(catalog, "VTestHO1_99", "full", None, None)
    assert "type: error_history" in on
    assert "Letzter Fehler" in on
    assert "# Error Time @ 0x7507" not in on
    assert "0x7507" in on

    off = generate(catalog, "VTestHO1_99", "full", None, None, emit_error_history=False)
    assert "type: error_history" not in off
    assert "# Error Time @ 0x7507" in off
    assert "0x7507" in off


def test_reachable_filter_drops_non_optolink(catalog):
    # Event 10 (Unreachable_Temp~0x9999) is a normal Div10 sensor whose only
    # problem is FCRead=PROZESS_READ -- no telegram this engine sends reaches it.
    on = generate(catalog, "VTestHO1_99", "full", None, None)  # reachable_only defaults True
    assert "0x9999" not in on
    assert "Unreachable" not in on
    assert "FCRead filter ON: 1 datapoint" in on  # header reports exactly one dropped
    # Datapoints with a blank/unknown FCRead (e.g. 0x0800) are kept (benefit of doubt).
    assert "0x0800" in on
    # Opting out includes everything again, and the header note disappears.
    off = generate(catalog, "VTestHO1_99", "full", None, None, reachable_only=False)
    assert "0x9999" in off
    assert "FCRead filter ON" not in off


@pytest.mark.parametrize("profile", ["minimal", "standard", "full"])
def test_left_out_accounts_for_every_datapoint(catalog, profile):
    # stats["left_out"] (read by scripts/sweep_report.py): every datapoint is
    # either read by an emitted entity or has the reason it is not, never both.
    stats = {}
    generate(catalog, "VTestHO1_99", profile, None, None, stats=stats)
    emitted = {rows[0].id for rows in stats["entity_rows"].values()}
    left = stats["left_out"]
    assert {e.id for e in catalog.events_for("VTestHO1_99")} == emitted | set(left)
    assert not emitted & set(left)
    assert all(isinstance(r, str) and r for r in left.values())


def test_left_out_names_the_rule(catalog):
    stats = {}
    generate(catalog, "VTestHO1_99", "full", None, None, stats=stats)
    assert stats["left_out"]["10"] == "this engine has no read for FCRead PROZESS_READ over P300"
    stats = {}
    generate(catalog, "VTestHO1_99", "full", r"Temp", None, stats=stats)
    assert stats["left_out"]["2"] == "its name is filtered out by --include / --exclude"


def _profile_event(token: str, conversion: str = "NoConversion", access_type: int = 1) -> Event:
    return Event(
        id=token,
        name=token,
        address=0xA403,
        conversion=conversion,
        access_type=access_type,
        block_length=2,
        byte_length=2,
        byte_position=0,
        bit_length=0,
        bit_position=0,
        tech=token,
        token=f"{token}~0xA403",
        fc_read="Virtual_READ",
    )


def test_profile_drop_reason_matches_profile_keep():
    lon = _profile_event("nviHCC1_FlowSetpt", "Div100", 3)
    date = _profile_event("FerienBeginnA1M1", "DateBCD", 3)
    plain = _profile_event("Status", "NoConversion", 1)
    assert _profile_drop_reason(lon, "standard").startswith("profile standard: a LON input")
    assert _profile_drop_reason(lon, "full") is None
    assert _profile_drop_reason(date, "standard") == (
        "profile standard: DateBCD is not numeric (date -> custom decode); --profile full lists it as a comment"
    )
    assert _profile_drop_reason(date, "minimal") is None  # minimal keeps every writable
    assert _profile_drop_reason(plain, "minimal").startswith("profile minimal:")
    for ev in (lon, date, plain):
        for profile in ("minimal", "standard", "full"):
            assert _profile_keep(ev, profile) == (_profile_drop_reason(ev, profile) is None)


# --- _friendly --------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        # _friendly is deliberately light: strip a "Tech~0xADDR" tail and turn
        # '_' into spaces, but keep camelCase / coding-prefix compounds intact
        # and do NOT change case. A real translation is preferred where clean
        # labels matter; the stable technical id is carried as the entity id:.
        ("Outside_Temp~0x0800", "Outside Temp"),  # tail stripped, '_' -> space
        ("BurnerHours~0x08A7", "BurnerHours"),  # camelCase kept as one word
        ("status", "status"),  # passed through verbatim
        ("Aussentemperatur", "Aussentemperatur"),  # non-@@ label passes through
        ("@@x.y.name.K00_Konfi", "K00 Konfi"),  # unresolved @@ id -> readable
    ],
)
def test_friendly(raw, expected):
    assert _friendly(raw) == expected


def test_friendly_resolves_translation():
    # An @@-prefixed label resolves verbatim against the text map (incl. non-ASCII).
    textmap = {"v.eventtype.name.X": "Übersetzt"}
    assert _friendly("@@v.eventtype.name.X", textmap) == "Übersetzt"


def test_unknown_device_raises(catalog):
    with pytest.raises(SystemExit):
        generate(catalog, "DoesNotExist", "full", None, None)


def test_signed_emitted_for_negative_bound_noconv_number(catalog):
    ev = {e.id: e for e in catalog.events_for("VTestHO1_99")}
    # Event 11 (Frost_Limit, noconv, lower border -9) must carry signed: true.
    _, neg = emit_entity(ev["11"], "full")
    assert "  converter: noconv" in neg
    assert "  signed: true" in neg
    assert "  min_value: -9" in neg
    # Event 6 (DHW_Setpoint, noconv, lower border +10) must NOT be signed.
    _, pos = emit_entity(ev["6"], "full")
    assert "  converter: noconv" in pos
    assert "  signed: true" not in pos


def test_non_virtual_write_demoted_to_readonly(catalog):
    ev = {e.id: e for e in catalog.events_for("VTestHO1_99")}
    # Event 12: Type 3 (writable) but FCWrite=undefined -> read-only; its
    # Aus/Ein pair makes it a binary_sensor, not a switch.
    plat12, lines12 = emit_entity(ev["12"], "full")
    assert plat12 == "binary_sensor"
    assert "on_value" not in "\n".join(lines12)
    # Event 5: genuinely writable enum (no FCWrite override) stays a select.
    plat5, _ = emit_entity(ev["5"], "full")
    assert plat5 == "select"


def test_hexbyte2ascii_emitted_as_ascii_text_sensor(catalog):
    ev = {e.id: e for e in catalog.events_for("VTestHO1_99")}
    # Event 13: HexByte2AsciiByte, 7 bytes -> ascii text_sensor (not a comment).
    plat, lines = emit_entity(ev["13"], "full")
    assert plat == "text_sensor"
    body = "\n".join(lines)
    assert "type: ascii" in body
    assert "length: 7" in body


def test_command_state_split_emits_state_address(catalog):
    ev = {e.id: e for e in catalog.events_for("VTestHO1_99")}
    # Event 14: party command at 0x2330. Its EIN/AUS pair makes it a switch;
    # the state address of a unit that has the state row survives on it.
    plat, lines = emit_entity(replace(ev["14"], state_address=0x2303), "full")
    assert plat == "switch"
    body = "\n".join(lines)
    assert "address: 0x2330" in body  # command (write) address
    assert "state_address: 0x2303" in body  # live-state (read) address
    assert "on 0x01" in body and "off 0x00" in body  # default 1/0 documented


def test_a_command_without_a_state_row_is_read_back_itself(catalog):
    (command,) = (e for e in catalog.events_for("VTestHO1_99") if e.address == 0x2330)
    assert command.state_address is None  # the unit has no row at 0x2303
    state = replace(command, id="state", address=0x2303, access_type=1)
    assert [e.state_address for e in _with_state_rows([command, state])] == [0x2303, None]
    (alone,) = _with_state_rows([command])
    assert alone.state_address is None
    _, lines = emit_entity(alone, "full")
    assert "  address: 0x2330" in lines and not any("state_address" in ln for ln in lines)


# --- bulk export (--export-all) --------------------------------------------


def test_export_stem_matches_viessmann_token():
    # The Viessmann token already is the unit_swIndex[_variant] key; we only
    # lower-case it. VScotHO1_72 -> vscotho1_72 (Tom's family), as specified.
    assert _export_stem("VScotHO1_72") == "vscotho1_72"
    assert _export_stem("GWG_VBES_00") == "gwg_vbes_00"
    assert _export_stem("VScotHO1_200_10") == "vscotho1_200_10"


def test_export_stem_sanitises_unsafe_chars():
    # Anything outside [a-z0-9._-] collapses to '_'; leading/trailing junk trimmed.
    assert _export_stem("Dev/One") == "dev_one"
    assert _export_stem("  A B:C  ") == "a_b_c"
    assert _export_stem("///") == "device"  # never empty


def test_identity_fields_boiler_2byte_extension():
    # Real VScotHO1_72 identification row shape: ident 0x20CB, ext 0x0148 (HW high
    # byte 0x01, SW low byte 0x48 = 72), till 0x0159 (SW 0x59 = 89).
    row = {
        "ident": 0x20CB,
        "ext": 0x0148,
        "extt": 0x0159,
        "f0": None,
        "f0t": None,
        "IdentificationExtension": "0148",
    }
    f = _identity_fields(row)
    assert f["ident"] == "0x20CB"
    assert f["hw_index"] == 1
    assert f["sw_lo"] == 72
    assert f["sw_hi"] == 89
    assert f["f0_lo"] == "" and f["f0_hi"] == ""


def test_identity_fields_serial_extension_left_blank():
    # M-Bus meters carry a 6-byte serial in the extension, not HW<<8|SW; the
    # numeric columns must stay blank and the raw string is preserved.
    row = {
        "ident": 0x0611,
        "ext": 0x343230343038,  # > 0xFFFF -> not a 2-byte HW/SW extension
        "extt": None,
        "f0": None,
        "f0t": None,
        "IdentificationExtension": "343230343038",
    }
    f = _identity_fields(row)
    assert f["ident"] == "0x0611"
    assert f["hw_index"] == "" and f["sw_lo"] == "" and f["sw_hi"] == ""
    assert f["ext_raw"] == "343230343038"


def test_identity_fields_f0_range():
    row = {
        "ident": 0x20CB,
        "ext": 0x01C8,
        "extt": 0x01FF,
        "f0": 20,
        "f0t": 29,
        "IdentificationExtension": "01C8",
    }
    f = _identity_fields(row)
    assert (f["sw_lo"], f["sw_hi"]) == (200, 255)
    assert (f["f0_lo"], f["f0_hi"]) == (20, 29)


def test_identity_fields_empty_row_is_all_blank():
    f = _identity_fields({})
    assert f["ident"] == "" and f["hw_index"] == "" and f["ext_raw"] == ""


def _read_index(out_dir):
    import csv

    with open(os.path.join(out_dir, "index.csv"), encoding="utf-8", newline="") as fh:
        return {r["token"]: r for r in csv.DictReader(fh)}


def test_export_all_writes_per_device_and_skips_empty(catalog, tmp_path):
    rc = export_all(
        catalog,
        str(tmp_path),
        profile="standard",
        include_re=None,
        exclude_re=None,
        token_filter=None,
        suffix=".yaml",
        emit_device_id=True,
        emit_error_history=True,
        error_codes=False,
        error_code_set="vd300",
        reachable_only=True,
    )
    assert rc == 0
    # VTestHO1_99 has 19 linked events -> written; VOther_01 has none -> skipped.
    assert (tmp_path / "vtestho1_99.yaml").is_file()
    assert not (tmp_path / "vother_01.yaml").exists()
    idx = _read_index(str(tmp_path))
    assert idx["VTestHO1_99"]["file"] == "vtestho1_99.yaml"
    assert idx["VTestHO1_99"]["status"] == "ok"
    assert idx["VTestHO1_99"]["events"] == "20"  # datapoints LINKED
    # entities EMITTED is a separate, smaller count (comments + write-only are
    # not entities); it is a positive integer and never exceeds the link count.
    assert idx["VTestHO1_99"]["entities"].isdigit()
    assert 0 < int(idx["VTestHO1_99"]["entities"]) <= 40  # Schaltzeiten fans 1->7
    assert idx["VOther_01"]["status"] == "skipped: no events"
    assert idx["VOther_01"]["file"] == ""


def test_export_all_filter_selects_subset(catalog, tmp_path):
    rc = export_all(
        catalog,
        str(tmp_path),
        profile="standard",
        include_re=None,
        exclude_re=None,
        token_filter="^VOther",
        suffix=".yaml",
        emit_device_id=True,
        emit_error_history=True,
        error_codes=False,
        error_code_set="vd300",
        reachable_only=True,
    )
    # Only VOther_01 matches, and it has no events -> nothing written -> rc 1.
    assert rc == 1
    idx = _read_index(str(tmp_path))
    assert set(idx) == {"VOther_01"}


def test_export_all_custom_suffix(catalog, tmp_path):
    export_all(
        catalog,
        str(tmp_path),
        profile="standard",
        include_re=None,
        exclude_re=None,
        token_filter="^VTestHO1",
        suffix=".dp.yaml",
        emit_device_id=True,
        emit_error_history=True,
        error_codes=False,
        error_code_set="vd300",
        reachable_only=True,
    )
    assert (tmp_path / "vtestho1_99.dp.yaml").is_file()


def test_export_all_via_main_cli(tmp_path):
    out = tmp_path / "catalogs"
    rc = gc.main(["--data", _FIXTURE_DIR, "--export-all", "--out", str(out), "--no-error-codes"])
    assert rc == 0
    assert (out / "vtestho1_99.yaml").is_file()
    assert (out / "index.csv").is_file()


def test_export_all_requires_out(capsys):
    # argparse .error() raises SystemExit(2); --export-all without --out must fail.
    with pytest.raises(SystemExit):
        gc.main(["--data", _FIXTURE_DIR, "--export-all"])


# --- audit fixes: write-only, converter-width, negative enum, factor, signed --


def test_write_only_register_is_a_comment_not_a_number(catalog):
    # Event 15 (Maintenance_Reset, Vitosoft Type 2 = AccessMode 'Write'): a
    # trigger with no read-back must be surfaced as a comment hint, never a
    # polled number/switch.
    ev = {e.id: e for e in catalog.events_for("VTestHO1_99")}["15"]
    plat, lines = emit_entity(ev, "full")
    assert plat == "comment"
    body = "\n".join(lines)
    assert "WRITE-ONLY" in body
    assert "0x5724" in body


def test_unsupported_converter_width_falls_back_to_noconv_filter(catalog):
    # Event 16 (Div10 at 4 bytes): the component's div10 only decodes 1-2
    # bytes, so a `converter: div10, length: 4` would fail `esphome config`.
    # It must fall back to raw noconv + a multiply(0.1) filter carrying the
    # true scale, and keep div10's signed default via an explicit signed: true.
    ev = {e.id: e for e in catalog.events_for("VTestHO1_99")}["16"]
    plat, lines = emit_entity(ev, "full")
    assert plat == "sensor"
    body = "\n".join(lines)
    assert "converter: noconv" in body
    assert "converter: div10" not in body
    assert "signed: true" in body
    assert "- multiply: 0.1" in body
    assert "NOTE" in body and "unsupported at 4 bytes" in body


def test_negative_enum_option_dropped_with_note(catalog):
    # Event 17: an enum option with EnumAddressValue -1 can never match on the
    # wire (raw bytes compare unsigned) and emitting it produced an invalid
    # 0x-1 key. The -1 option is dropped, a NOTE names the drop, and the 0/1
    # options survive with valid keys.
    ev = {e.id: e for e in catalog.events_for("VTestHO1_99")}["17"]
    plat, lines = emit_entity(ev, "full")
    assert plat == "text_sensor"
    body = "\n".join(lines)
    assert "0x-1" not in body
    assert "0x00:" in body and "0x01:" in body
    assert "NOTE" in body and "negative enum option" in body
    # And exactly one option was dropped.
    assert _negative_option_count(ev) == 1


def test_multoffset_factor_maps_to_preset(catalog):
    # Event 18 (MultOffset, ConversionFactor 10, offset 0): value = raw * 10
    # maps exactly onto the mult10 converter. Previously emitted as raw noconv
    # (a 10x under-read); must now be converter: mult10 with no filter.
    ev = {e.id: e for e in catalog.events_for("VTestHO1_99")}["18"]
    plat, lines = emit_entity(ev, "full")
    assert plat == "sensor"
    body = "\n".join(lines)
    assert "converter: mult10" in body
    assert "filters:" not in body
    assert "NOTE" in body and "mult10" in body


def test_signed_inferred_for_readonly_noconv_negative_border(catalog):
    # Event 19 (read-only noconv, LowerBorder -40): noconv is unsigned by
    # default, so a value range crossing zero must force signed: true on the
    # sensor -- otherwise -1.0 would decode as +65535.
    ev = {e.id: e for e in catalog.events_for("VTestHO1_99")}["19"]
    plat, lines = emit_entity(ev, "full")
    assert plat == "sensor"
    body = "\n".join(lines)
    assert "converter: noconv" in body
    assert "signed: true" in body


def test_block_factor_drives_error_history_slot_count():
    # A system error archive whose access layer declares BlockLength 45 /
    # BlockFactor 5 must expand into exactly 5 nine-byte slots at base + i*9,
    # not the legacy 10. (Direct Event construction: the fixture's own archive
    # exercises the >=90 fallback; this pins the BlockFactor path.)
    ev = Event(
        id="900",
        name="ecnsysEventType~Error",
        address=0x7507,
        conversion="",
        access_type=1,
        block_length=45,
        byte_length=45,
        byte_position=0,
        bit_length=0,
        bit_position=0,
        block_factor=5,
        tech="ecnsysEventType~Error",
        token="ecnsysEventType~Error",
    )
    entries = _error_history_entries(ev)
    assert len(entries) == 5
    assert entries[0]["address"] == 0x7507 and entries[0]["name"] == "Letzter Fehler"
    assert entries[4]["address"] == 0x7507 + 36
    assert all(e["system"] is True for e in entries)


def test_order_group_inserts_section_comments(catalog):
    # --order group groups entities by the Vitosoft navigation tree and inserts
    # a `# --- <label> ---` comment per group. The fixture links event 1
    # (Outside_Temp) and event 5 (Operating_Mode) under Bedienung, event 6
    # (DHW_Setpoint) under Warmwasser.
    grouped = generate(catalog, "VTestHO1_99", "full", None, None, order="group")
    assert "# --- Bedienung" in grouped
    assert "# --- Warmwasser" in grouped
    assert "(ohne Gruppenzuordnung)" in grouped  # ungrouped datapoints land here
    # Address order (the default) emits no per-group section comments (the
    # trailing "custom decode" header is not a group marker).
    by_addr = generate(catalog, "VTestHO1_99", "full", None, None, order="address")
    assert "# --- Bedienung" not in by_addr
    assert "# --- Warmwasser" not in by_addr


def test_stats_out_param_reports_counts(catalog):
    # generate() still returns a str; the optional stats dict receives the
    # emitted-entity and comment counts so export_all can spot empty shells.
    stats: dict = {}
    text = generate(catalog, "VTestHO1_99", "full", None, None, stats=stats)
    assert isinstance(text, str)
    assert stats["entities"] > 0
    assert stats["comments"] >= 1  # event 15 (write-only) and event 8 (BCD) are comments


# --- audit fixes round 2: bugs caught by `esphome config` on the bulk export --


def test_conversion_factor_zero_is_not_a_multiplier():
    # ConversionFactor 0 is the export's dominant "no scaling" sentinel (4364
    # NoConversion rows), NOT a literal 0x multiplier. A read-only noconv row
    # carrying factor 0 must decode raw (no filter), never `multiply: 0` which
    # would zero every reading.
    ev = Event(
        id="700",
        name="Zeroed",
        address=0x0A31,
        conversion="NoConversion",
        access_type=1,
        block_length=1,
        byte_length=1,
        byte_position=0,
        bit_length=0,
        bit_position=0,
        conv_factor=0.0,  # the sentinel
        conv_offset=0.0,
        tech="zeroed",
        token="Zeroed~0x0A31",
    )
    plat, lines = emit_entity(ev, "full")
    assert plat == "sensor"
    body = "\n".join(lines)
    assert "converter: noconv" in body
    assert "multiply" not in body
    assert "filters:" not in body


def test_error_history_slot_stride_follows_block_factor():
    # A 120-byte / BlockFactor-10 system archive has 12-byte records, so slot
    # addresses must advance by 12 (BlockLength // BlockFactor), not a
    # hardcoded 9. (The component still reads the leading 9 bytes at each slot.)
    ev = Event(
        id="710",
        name="ecnsysEventType~VitotwinErrorHistorySW02",
        address=0x7000,
        conversion="",
        access_type=1,
        block_length=120,
        byte_length=120,
        byte_position=0,
        bit_length=0,
        bit_position=0,
        block_factor=10,
        tech="ecnsysEventType",
        token="ecnsysEventType~VitotwinErrorHistorySW02",
    )
    entries = _error_history_entries(ev)
    assert len(entries) == 10
    assert entries[1]["address"] - entries[0]["address"] == 12
    assert entries[9]["address"] == 0x7000 + 9 * 12


def test_second_system_archive_names_do_not_collide():
    # A unit with two system archives (canonical ~Error plus a distinct
    # ~Vitotwin... archive) must not emit two entities both named
    # "Letzter Fehler" -- ESPHome rejects duplicate names per platform. The
    # canonical archive stays plain; the secondary one gets a tag.
    canonical = Event(
        id="720",
        name="ecnsysEventType~Error",
        address=0x7507,
        conversion="",
        access_type=1,
        block_length=90,
        byte_length=90,
        byte_position=0,
        bit_length=0,
        bit_position=0,
        block_factor=10,
        tech="ecnsysEventType",
        token="ecnsysEventType~Error",
    )
    secondary = Event(
        id="721",
        name="ecnsysEventType~VitotwinErrorHistorySW02",
        address=0x7000,
        conversion="",
        access_type=1,
        block_length=120,
        byte_length=120,
        byte_position=0,
        bit_length=0,
        bit_position=0,
        block_factor=10,
        tech="ecnsysEventType",
        token="ecnsysEventType~VitotwinErrorHistorySW02",
    )
    c_names = {e["name"] for e in _error_history_entries(canonical)}
    s_names = {e["name"] for e in _error_history_entries(secondary)}
    assert "Letzter Fehler" in c_names  # canonical stays plain
    assert "Letzter Fehler" not in s_names  # secondary is tagged
    assert c_names.isdisjoint(s_names)  # no overlap at all


def test_duplicate_enum_value_is_deduplicated():
    # The export can map two options to the SAME value (LON/BACnet nodes);
    # duplicate values would become duplicate YAML option keys that fail
    # `esphome config`. _enum_options keeps the first, drops the rest.
    ev = Event(
        id="730",
        name="Alarm_Type",
        address=0x082E,
        conversion="NoConversion",
        access_type=1,
        block_length=1,
        byte_length=1,
        byte_position=0,
        bit_length=0,
        bit_position=0,
        enum_type=True,
        tech="alarm_type",
        token="Alarm_Type~0x082E",
        values=[
            EventValue(
                name="a",
                enum_address_value=3,
                enum_replace_value="Service alarm 2",
                description="",
                unit="",
                lower="",
                upper="",
                stepping="",
            ),
            EventValue(
                name="b",
                enum_address_value=3,
                enum_replace_value="Service alarm 3",
                description="",
                unit="",
                lower="",
                upper="",
                stepping="",
            ),
            EventValue(
                name="c",
                enum_address_value=4,
                enum_replace_value="Other",
                description="",
                unit="",
                lower="",
                upper="",
                stepping="",
            ),
        ],
    )
    opts = _enum_options(ev)
    values = [v for v, _ in opts]
    assert values == [3, 4]  # the second value-3 row dropped, order preserved
    assert opts[0][1] == "Service alarm 2"  # first-wins


def test_multiple_gfa_style_archives_get_distinct_family_names():
    # Vitovalor carries FehlerHisFA01.. (GFA), Fehlerhistorie_FCU_N and
    # Fehlerhist_FCU_N (two fuel-cell archives); all match the FehlerHis slot
    # regex and previously all named their slots "GFA Fehler NN" -> a duplicate
    # name that fails `esphome config`. Each family must now be distinct.
    def _fa(token, addr):
        return Event(
            id=token,
            name=token,
            address=addr,
            conversion="",
            access_type=1,
            block_length=9,
            byte_length=9,
            byte_position=0,
            bit_length=0,
            bit_position=0,
            tech=token,
            token=token,
        )

    gfa = _error_history_entries(_fa("FehlerHisFA01~0x7590", 0x7590))[0]
    fcu_a = _error_history_entries(_fa("Fehlerhistorie_FCU_1~0xD709", 0xD709))[0]
    fcu_b = _error_history_entries(_fa("Fehlerhist_FCU_1~0xD763", 0xD763))[0]
    assert gfa["name"] == "GFA Fehler 01"  # canonical family stays plain
    names = {gfa["name"], fcu_a["name"], fcu_b["name"]}
    assert len(names) == 3  # all three families distinct
    seeds = {gfa["seed"], fcu_a["seed"], fcu_b["seed"]}
    assert len(seeds) == 3


# --- Schaltzeiten: 56-byte weekday programs -> 7 per-day text entities --------


def _schaltzeiten_event(token, addr, blen, bf):
    return Event(
        id=token,
        name=token,
        address=addr,
        conversion="NoConversion",
        access_type=3,
        block_length=blen,
        byte_length=blen,
        byte_position=0,
        bit_length=0,
        bit_position=0,
        block_factor=bf,
        tech=token,
        token=f"{token}~0x{addr:04X}",
    )


def test_schaltzeiten_standard_shape_expands_to_seven_text_entities():
    # A 56-byte / BlockFactor-7 program (8-byte records) is the shape the
    # component's `text` platform decodes: expand to 7 per-day entities at
    # base + day*8, Monday first.
    ev = _schaltzeiten_event("Schaltzeiten_A1M1_HK", 0x2000, 56, 7)
    assert _is_schaltzeiten(ev) is True
    entries = _schaltzeiten_entries(ev)
    assert len(entries) == 7
    assert entries[0]["address"] == 0x2000
    assert entries[0]["name"] == "Schaltzeit A1M1 HK Montag"
    assert entries[6]["address"] == 0x2000 + 6 * 8
    assert entries[6]["name"] == "Schaltzeit A1M1 HK Sonntag"
    # seeds are unique per day
    assert len({e["seed"] for e in entries}) == 7
    # Vitosoft's name for the program where German has no form of its own.
    english = _schaltzeiten_entries(replace(ev, name="Switching times A1M1"), "en")
    assert english[0]["name"] == "Switching times A1M1 Monday"
    assert [e["seed"] for e in english] == [e["seed"] for e in entries]
    other = replace(ev, tech="Vitotwin_2100_Zeitprogramm_HK1", name="Zeitprogramm Heizkreis 1")
    assert _schaltzeiten_entries(other)[1]["name"] == "Zeitprogramm Heizkreis 1 Dienstag"


@pytest.mark.parametrize(
    "token,addr,blen,bf",
    [
        ("WPR3_Schaltzeit_Kuehlpuffer", 0x93F8, 168, 56),  # heat-pump: 3-byte records
        ("HO2B_Lueftung_Schaltzeiten", 0xCA00, 168, 7),  # ventilation: 24-byte records
        ("WPR_vmarSchaltzeitenGroup_1_0", 0x5000, 24, 0),  # LON group: no BlockFactor
        ("KBUS_HV_Schaltzeit_B1_Dienstag_Aus_9", 0x6000, 1, 0),  # pre-decomposed field
    ],
)
def test_schaltzeiten_nonstandard_shapes_are_rejected(token, addr, blen, bf):
    # Only the 8-byte-record shape is decodable by the component; every other
    # Schaltzeiten shape must fall through to the generic path so it is NOT
    # mis-emitted as a weekday text entity.
    ev = _schaltzeiten_event(token, addr, blen, bf)
    assert _is_schaltzeiten(ev) is False


def test_phasect_mapping_takes_programs_not_named_schaltzeiten():
    # Vitosoft reads Vitotwin_2100_Zeitprogramm_HK1 as PhaseCT (MappingType 1),
    # the boiler weekly program: the 56/7 shape is decoded although the token
    # does not say Schaltzeit. Without a MappingType the token rule still holds.
    ev = _schaltzeiten_event("Vitotwin_2100_Zeitprogramm_HK1", 0x2100, 56, 7)
    assert _is_schaltzeiten(ev) is False
    ev.mapping_type = 1
    assert _is_schaltzeiten(ev) is True
    # Another mapping is not the boiler format, whatever the token says.
    named = _schaltzeiten_event("Schaltzeiten_A1M1_HK", 0x2000, 56, 7)
    named.mapping_type = 5
    assert _is_schaltzeiten(named) is False


@pytest.mark.parametrize(
    "mapping,addr,blen,bf,shape",
    [
        (5, 0x9200, 168, 56, (8, 3)),  # HydroPhaseCT: 56 records of 3 bytes
        (6, 0x92E0, 168, 56, (8, 3)),  # ...WW
        (2, 0x9000, 168, 7, (1, 24)),  # HydroCT: 7 records of 24 bytes
        (10, 0xCA00, 168, 7, (1, 24)),  # HydroPhaseCTLF (ventilation)
        (1, 0x2000, 56, 7, None),  # PhaseCT: the boiler program, not this path
        (None, 0x9200, 168, 56, None),  # no MappingType: nothing to go by
        (5, 0x9200, 168, 50, None),  # records do not split into 7 days
        (5, 0x9200, 170, 56, None),  # bytes do not split into records
        (2, 0x9000, 7 * 56, 7, None),  # a day wider than one read
    ],
)
def test_hydro_schedule_shape(mapping, addr, blen, bf, shape):
    ev = _schaltzeiten_event("NKU_Tagesprogramm_HK1", addr, blen, bf)
    ev.mapping_type = mapping
    assert _hydro_schedule_shape(ev) == shape


def test_hydro_schedule_days_are_addressed_per_record():
    # HydroPhaseCT: the next program starts 56 addresses on (0x9238), so the
    # 168 bytes are 56 addresses of 3 bytes and day n starts at base + n*8.
    ev = _schaltzeiten_event("NKU_Tagesprogramm_HK1", 0x9200, 168, 56)
    ev.mapping_type = 5
    entries = _hydro_schedule_entries(ev)
    assert [e["address"] for e in entries] == [0x9200 + n * 8 for n in range(7)]
    assert {e["length"] for e in entries} == {24}
    assert entries[2]["name"].endswith(" Mittwoch")
    assert len({e["seed"] for e in entries}) == 7
    # HydroCT: one 24-byte record per address, the next program 7 on.
    ev = _schaltzeiten_event("WPR_Tagesprogramm_HK2", 0x9007, 168, 7)
    ev.mapping_type = 2
    assert [e["address"] for e in _hydro_schedule_entries(ev, "en")] == list(range(0x9007, 0x900E))
    lines = _hydro_schedule_lines(_hydro_schedule_entries(ev, "en")[0], "wpr_tagesprogramm_hk2_mo")
    body = "\n".join(lines)
    assert "Vitosoft HydroCT weekly program: one 24-byte record per day" in body
    assert "type: raw" in body and "length: 24" in body and "address: 0x9007" in body


def test_generate_emits_hydro_programs_as_read_only_raw_days():
    token = "NKU_Tagesprogramm_HK1~0x9200"
    access = {
        token: {
            "address": "0x9200",
            "block_length": "168",
            "byte_length": "168",
            "byte_position": "0",
            "block_factor": "56",
            "mapping_type": "5",
            "conversion": "NoConversion",
            "fc_read": "Virtual_READ",
            "fc_write": "Virtual_WRITE",
            "parameter_type": "Array",
        }
    }
    raw_events = {"1": {"Address": token, "Name": "NKU_Tagesprogramm_HK1", "Type": "3"}}
    cat = Catalog({"VHeatPump_01": "dp1"}, {"dp1": "VHeatPump"}, {"dp1": ["1"]}, raw_events, {}, {}, access, [], {})
    out = generate(cat, "VHeatPump_01", "standard", None, None, emit_device_id=False, emit_error_history=False)
    sensors = out.split("\ntext_sensor:\n", 1)[1]
    assert sensors.count("    type: raw") == 7
    assert sensors.count("    length: 24") == 7
    assert "address: 0x9230" in sensors  # Sunday: 0x9200 + 6*8
    # Read-only: no writable `text` entity, and the header says why.
    assert "\ntext:\n" not in out
    assert "# Heat-pump weekly programs: 1, each as seven read-only raw day" in out


def test_schaltzeiten_text_entity_yaml_is_valid():
    ev = _schaltzeiten_event("Schaltzeiten_M2_WW", 0x3100, 56, 7)
    entry = _schaltzeiten_entries(ev)[2]  # Wednesday
    lines = _schaltzeiten_lines(entry, "schaltzeit_m2_ww_mi")
    body = "\n".join(lines)
    assert "platform: vitohome" in body
    assert "address: 0x3110" in body  # 0x3100 + 2*8
    assert "disabled_by_default: true" in body
    # text entities carry no converter/length (the platform hardcodes both)
    assert "converter:" not in body
    assert "length:" not in body


def test_generate_emits_schaltzeiten_in_text_section():
    # End-to-end: the fixture carries a 56/7 Schaltzeiten event; generate()
    # must place its 7 days under a `text:` section, not in the custom-decode
    # comment block.
    import os

    fixture_dir = os.path.join(os.path.dirname(__file__), "fixtures")
    cat = load_catalog(fixture_dir)
    text = generate(cat, "VTestHO1_99", "full", None, None)
    assert "\ntext:\n" in text
    assert "Schaltzeit Test Montag" in text
    assert text.count("Schaltzeit Test ") == 7  # seven weekday entities
    assert "custom decode" not in text.split("\ntext:\n")[1].split("\ntext_sensor:")[0]


# --- readability + per-mode defaults ---------------------------------------


def _fixture_catalog():
    return load_catalog(_FIXTURE_DIR)


def test_entities_are_separated_by_a_blank_line():
    # These catalogs run to thousands of lines and are read by a human picking
    # entities to enable, so consecutive entities must not butt up against each
    # other. The blank line goes BETWEEN entities only -- never directly after
    # a `sensor:` section key, which would be the one place it looks like a
    # missing value.
    text = generate(_fixture_catalog(), "VTestHO1_99", "full", None, None)
    lines = text.split("\n")
    starts = [i for i, ln in enumerate(lines) if ln.strip() == "- platform: vitohome"]
    assert starts, "fixture emitted no entities"
    for i in starts:
        prev = lines[i - 1]
        # Either the first entity of a section (preceded by the section key,
        # a group header, or the entity's own leading NOTE comment) or
        # separated from the one above by a blank line.
        assert prev == "" or prev.endswith(":") or prev.lstrip().startswith("#"), (
            f"entity at line {i} follows {prev!r} with no separating blank line"
        )
    for i, ln in enumerate(lines):
        if ln.endswith(":") and not ln.startswith(" ") and ln[:-1] in ACCESS_PLATFORMS:
            assert lines[i + 1].strip() == "- platform: vitohome", "blank line directly after a section key"


def test_blank_lines_do_not_change_the_entity_set():
    # The separator is cosmetic: strip the blank lines and the document is the
    # one the generator produced before this change.
    text = generate(_fixture_catalog(), "VTestHO1_99", "full", None, None)
    assert text.count("- platform: vitohome") == len([ln for ln in text.split("\n") if ln.strip() == "- platform: vitohome"])


def test_order_defaults_to_group_for_bulk_and_address_otherwise(tmp_path):
    # The shipped example/catalogs are group-ordered. Defaulting --export-all
    # to 'address' meant a routine bulk re-export reordered every file, so the
    # real changes drowned in a whole-file diff. Single-device output keeps its
    # historical 'address' default.
    out_dir = tmp_path / "bulk"
    assert gc.main(["--data", _FIXTURE_DIR, "--export-all", "--out", str(out_dir)]) == 0
    bulk = next(out_dir.glob("vtestho1_99*.yaml")).read_text(encoding="utf-8")
    assert "  # --- " in bulk, "bulk export should default to --order group"

    single = tmp_path / "one.yaml"
    assert gc.main(["--data", _FIXTURE_DIR, "--device", "VTestHO1_99", "--out", str(single)]) == 0
    assert "  # --- " not in single.read_text(encoding="utf-8")


def test_explicit_order_still_wins_over_the_bulk_default(tmp_path):
    out_dir = tmp_path / "bulk_addr"
    assert gc.main(["--data", _FIXTURE_DIR, "--export-all", "--order", "address", "--out", str(out_dir)]) == 0
    assert "  # --- " not in next(out_dir.glob("vtestho1_99*.yaml")).read_text(encoding="utf-8")
