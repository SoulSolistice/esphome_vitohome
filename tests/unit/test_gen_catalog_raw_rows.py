"""Rows whose plain reading published a wrong or misleading value.

Each case is a row of the Vitosoft export, found by comparing the catalogs with
the raw XML: seconds shown as minutes, a scaled value left raw under its unit, a
string read as a number, a write whose size the export does not give, a flag
whose "on" means "not".

    python -m pytest tests/unit/test_gen_catalog_raw_rows.py -q
"""

import os
import sys

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SCRIPTS = os.path.join(_REPO_ROOT, "scripts")
for _p in (_SCRIPTS, _REPO_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from vitocatalog.emitter import emit_entity  # noqa: E402
from vitocatalog.models import Event, EventValue  # noqa: E402
from vitocatalog.row_fixes import ROW_FIXES, fix_row  # noqa: E402
from vitocatalog.transforms import _enum_options, _scale_from_bounds  # noqa: E402


def _ev(tech, address, conversion="NoConversion", length=2, **over):
    kw = {"id": tech, "name": tech, "tech": tech, "address": address, "conversion": conversion, "access_type": 1}
    kw |= {"block_length": length, "byte_length": length, "byte_position": 0, "bit_length": 0, "bit_position": 0}
    kw |= {"fc_read": "Virtual_READ", "fc_write": "undefined", "parameter_type": "Int"}
    return Event(**(kw | over))


def _options(*pairs):
    return [EventValue(enum_address_value=v, description=text) for v, text in pairs]


def test_seconds_are_shown_as_minutes():
    ev = _ev("Kas_Zuschaltintegral", 0x5620, "Sec2Minute", 4, unit="K·min", parameter_type="SInt")
    platform, lines = emit_entity(ev, "full")
    assert platform == "sensor"
    assert "    - multiply: 0.0166666666667" in lines
    assert "  signed: true  # Vitosoft ParameterType SInt" in lines
    # The integral rises and falls.
    assert "  state_class: measurement" in lines


def test_borders_no_whole_steps_apart_mean_a_signed_raw_value():
    ev = _ev("nvoNodeOATemp", 0x084A, lower="-273.317", upper="327.66", stepping="0.01", unit="°C")
    bounds = _scale_from_bounds(ev)
    assert (bounds.kind, bounds.scale, bounds.offset, bounds.raw_hi) == ("signed", 0.01, 0.0, 32766)
    _, lines = emit_entity(ev, "full")
    assert "    - multiply: 0.01" in lines
    assert "  signed: true" in lines


def test_borders_whole_steps_apart_stay_ambiguous_and_take_no_unit():
    ev = _ev("K70_NRP_KonfiOffsetAussentemperatur", 0x7770, length=1, lower="-5", upper="5", stepping="0.1", unit="K")
    assert _scale_from_bounds(ev).kind == "ambiguous"
    _, lines = emit_entity(ev, "full")
    assert not any("unit_of_measurement" in ln or "multiply" in ln for ln in lines)


def test_an_unknown_conversion_leaves_the_raw_value_without_a_unit():
    ev = _ev("LetzteBrennerWartung", 0x7570, "LastBurnerCheck", 4, unit="h")
    _, lines = emit_entity(ev, "full")
    assert any("'LastBurnerCheck' has no preset" in ln for ln in lines)
    assert not any("unit_of_measurement" in ln or "device_class" in ln for ln in lines)


def test_a_short_string_is_no_number():
    ev = _ev("vcLanLaendercode", 0xAD75, "FixedStringTerminalZeroes", 3, parameter_type="String")
    platform, lines = emit_entity(ev, "full")
    assert platform == "text_sensor"
    assert "  type: raw" in lines


def test_a_row_without_a_length_is_not_written():
    # WPR3_PV_7E06 ~0x7E06: read+write, but no function codes and no length.
    ev = _ev("WPR3_PV_7E06", 0x7E06, length=0, access_type=3, fc_read="", fc_write="", parameter_type="")
    ev.values = _options((0, "AUS"), (1, "EIN"))
    platform, lines = emit_entity(ev, "full")
    assert platform == "binary_sensor"
    assert any("a write would guess its size -> read-only" in ln for ln in lines)


def test_an_option_past_the_declared_width_is_noted():
    ev = _ev("Vitotwin_6052_Status_Zusatzerzeuger", 0x6052, length=1)
    ev.values = _options((2, "Störung"), (0x129, "Mindestvolumenstrom unterschritten"))
    _, lines = emit_entity(ev, "full")
    assert "  length: 2" in lines
    assert any("need 2 bytes, the export declares 1" in ln for ln in lines)


def test_a_read_only_flag_says_what_its_states_mean():
    ev = _ev("WPR_RelaisStatus_Sammelstoerung", 0x0491, length=1, bit_length=1, bit_position=7)
    ev.values = _options((0, "OK"), (1, "NICHT VORHANDEN"))
    platform, lines = emit_entity(ev, "full")
    assert platform == "binary_sensor"
    assert "  # on = NICHT VORHANDEN; off = OK" in lines
    ev.values = _options((0, "AUS"), (1, "EIN"))
    _, lines = emit_entity(ev, "full")
    assert not any(ln.startswith("  # on =") for ln in lines)


def test_a_string_inside_a_block_is_read_with_the_block():
    # RF_AllgemeinInfo_Fehlerbits: 4 bytes at the start of 12.
    ev = _ev("RF_AllgemeinInfo_Fehlerbits", 0x0C20, length=4, block_length=12, parameter_type="String")
    platform, lines = emit_entity(ev, "full")
    assert platform == "sensor"
    assert "  length: 12" in lines and "  byte_length: 4" in lines


def _limits(lines):
    return [ln.strip() for ln in lines if ln.strip().startswith(("min_value:", "max_value:", "step:"))]


def _writable(tech, address, lower, upper, stepping, conversion="Div10"):
    limits = {"lower": lower, "upper": upper, "stepping": stepping, "parameter_type": "SInt"}
    return _ev(tech, address, conversion, access_type=3, fc_write="Virtual_WRITE", **limits)


def test_a_row_that_contradicts_its_sibling_is_read_like_it():
    # The second compressor's limits as the export has them, and the first one's.
    second = _writable("WPR_Verdichter2_Heissgastemp_Grenzwert", 0x5121, "1000", "1400", "10")
    first = _writable("WPR_Verdichter1_Heissgastemp_Grenzwert", 0x5021, "100", "140", "1")
    _, lines = emit_entity(fix_row(second), "full")
    assert (
        _limits(lines) == _limits(emit_entity(fix_row(first), "full")[1]) == ["min_value: 100", "max_value: 140", "step: 1"]
    )
    note = "Vitosoft has Div10 1000..1400 step 10 here, read like WPR_Verdichter1_Heissgastemp_Grenzwert"
    assert f"  # NOTE: {note}" in lines


def test_a_mixer_band_is_not_ten_times_too_wide():
    # One row per family the export leaves without a conversion.
    for tech, lower, upper, stepping, limits in (
        ("WPR_HK1_Neigung_Kuehlkennlinie", "0", "35", "1", ("0", "3.5", "0.1")),
        ("WPR_HK3_Tastband_NCMischer", "20", "400", "5", ("2", "40", "0.5")),
        ("WPR_extWE_Totband_extWEMischer", "5", "30", "1", ("0.5", "3", "0.1")),
        ("WPR_extWE_Niveau_extWEMischer", "-200", "200", "10", ("-20", "20", "1")),
        ("WPR_Anlagenkonfig_Wertebereich0_10V", "0", "1000", "1", ("0", "100", "0.1")),
    ):
        ev = fix_row(_writable(tech, 0x201D, lower, upper, stepping, "NoConversion"))
        _, lines = emit_entity(ev, "full")
        assert "  converter: div10" in lines
        assert _limits(lines) == [f"min_value: {limits[0]}", f"max_value: {limits[1]}", f"step: {limits[2]}"]


def test_a_row_of_unsettled_scale_says_so():
    ev = fix_row(_writable("WPR3_Lueftung_7D27", 0x7D27, "0", "100", "1", "NoConversion"))
    _, lines = emit_entity(ev, "full")
    assert _limits(lines) == ["min_value: 0", "max_value: 100", "step: 1"]
    assert any(ln.startswith("  # NOTE: the scale is not confirmed") for ln in lines)


def test_every_fixed_row_says_why():
    assert all(bool(fix.like) != bool(fix.reason) for fix in ROW_FIXES.values())


def test_a_row_the_export_corrects_is_not_scaled_again():
    corrected = _writable("WPR_Verdichter2_Heissgastemp_Grenzwert", 0x5121, "100", "140", "1")
    assert fix_row(corrected) == corrected


def test_a_slope_in_raw_tenths_is_not_ten_times_too_steep():
    _, lines = emit_entity(fix_row(_writable("WPR_HK1_Neigung_Heizkennlinie", 0x2007, "0", "35", "1")), "full")
    assert _limits(lines) == ["min_value: 0", "max_value: 3.5", "step: 0.1"]


def test_tenths_without_a_conversion_are_not_whole_degrees():
    ev = fix_row(_writable("WPR_Verdichter1_Temp_Abtaubeginn", 0x500F, "-200", "200", "1", "NoConversion"))
    _, lines = emit_entity(ev, "full")
    assert "  converter: div10" in lines
    assert _limits(lines) == ["min_value: -20", "max_value: 20", "step: 0.1"]


def test_limits_no_whole_steps_apart_mean_a_raw_step():
    for lower, upper, stepping, step in (("0", "3.5", "1", "0.1"), ("-15", "40", "10", "1"), ("0.5", "20", "1", "0.1")):
        _, lines = emit_entity(_writable("WPR3_Kuehlkennlinie", 0x7111, lower, upper, stepping), "full")
        assert _limits(lines) == [f"min_value: {lower}", f"max_value: {upper}", f"step: {step}"]


def test_limits_whole_steps_apart_are_left_alone():
    for conversion, upper, stepping in (("Div10", "20", "0.5"), ("Div10", "60", "1"), ("NoConversion", "35", "10")):
        _, lines = emit_entity(_writable("WPR_Hysterese", 0x7003, "0", upper, stepping, conversion), "full")
        assert _limits(lines) == ["min_value: 0", f"max_value: {upper}", f"step: {stepping}"]


def _yes_no(*texts):
    """Options 0 and 1 from (Description, German UI text, English UI text)."""
    return [EventValue(enum_address_value=n, description=d, label_de=de, label=en) for n, (d, de, en) in enumerate(texts)]


def test_a_switch_whose_two_texts_contradict_each_other_is_not_written():
    # WPR_Anlagenkonfig_Schwimmbad ~0x7008 as the export has it (labels.toml settles it).
    limits = {"access_type": 3, "fc_write": "Virtual_WRITE", "enum_type": True, "length": 1}
    swapped = _yes_no(("JA", "Nein", "No"), ("NEIN", "Ja", "Yes"))
    platform, lines = emit_entity(_ev("WPR_Schwimmbad", 0x7008, values=swapped, **limits), "full")
    assert platform not in ("switch", "select")
    assert any("two texts name yes and no the other way round" in ln for ln in lines)
    agreed = _yes_no(("NEIN", "Nein", "No"), ("JA", "Ja", "Yes"))
    assert emit_entity(_ev("WPR_Schwimmbad", 0x7008, values=agreed, **limits), "full")[0] == "switch"


def test_a_description_that_names_nothing_gives_way_to_the_ui_text():
    # K33_NRx_FunktionAusgang1 ~0x7733 and K2E_NRx_KonfiKennungFunkATS ~0x7730, in a German catalog.
    same = [("AM1FunktionAusgang1", "0: Zirkulationspumpe"), ("AM1FunktionAusgang1", "1: Heizkreispumpe")]
    bare = [("0", "0: Ohne Modul"), ("1", "1: Mit Modul")]
    good = [("0: ZP", "Zirkulationspumpe"), ("1: HKP", "Heizkreispumpe")]
    # One text on two options, and the UI text tells them apart no better.
    kept = [("Referenzfehler", "unbekannt"), ("Referenzfehler", "unbekannt")]
    for texts, shown in (
        (same, [t for _, t in same]),
        (bare, [t for _, t in bare]),
        (good, [d for d, _ in good]),
        (kept, [d for d, _ in kept]),
    ):
        values = [EventValue(enum_address_value=n, description=d, label_de=t) for n, (d, t) in enumerate(texts)]
        ev = _ev("K33", 0x7733, length=1, enum_type=True, values=values)
        assert [label for _, label in _enum_options(ev)] == shown


def test_a_scaled_value_with_an_option_stays_a_number():
    """Vitosoft lists 8 = "Flashprogrammierung" on the solar module's Sensor 7."""
    ev = _ev("NRP_SM1_Sensor_7", 0x0438, "Div10", parameter_type="SInt", values=_options((8, "Flashprogrammierung")))
    platform, lines = emit_entity(fix_row(ev), "full")
    assert platform == "sensor"
    assert "  converter: div10" in lines
    assert '  unit_of_measurement: "°C"' in lines
    assert not any("options" in ln for ln in lines)


def test_a_password_is_not_shown_unasked():
    shown = {
        tech: "  disabled_by_default: true" not in emit_entity(_ev(tech, 0xD0E2, "HexByte2AsciiByte", 16), "full")[1]
        for tech in ("NRP_SA171_Psw", "NRP_SA171_PasswordAccessPoint", "HWHerstellNrRegelung")
    }
    assert shown == {"NRP_SA171_Psw": False, "NRP_SA171_PasswordAccessPoint": False, "HWHerstellNrRegelung": True}


def test_a_setting_with_only_off_is_not_written():
    values = _options((0, "Aus"), (1, "Ein"))
    kw = {"access_type": 3, "fc_write": "Virtual_WRITE", "values": values, "parameter_type": "Byte"}
    assert emit_entity(fix_row(_ev("WPR3_PV_Warmwasser", 0x7E11, length=1, **kw)), "full")[0] == "switch"
    platform, lines = emit_entity(fix_row(_ev("WPR3_PV_Schwimmbad", 0x7E14, length=1, **kw)), "full")
    assert platform == "binary_sensor"
    assert any("Vitosoft lists only 0 (off)" in ln for ln in lines)


def test_a_sum_over_a_day_is_no_running_total():
    def state_class(name, tech="X", conversion="NoConversion"):
        ev = _ev(tech, 0x1940, conversion, 4, unit="Wh", name=name, name_de=name)
        return next((ln.split(": ")[1] for ln in emit_entity(ev, "full")[1] if "state_class" in ln), None)

    assert state_class("Solarertrag Aktueller Tag") == "total_increasing"
    assert state_class("Solarertrag 2 Tage zurück") is None
    assert state_class("Gasverbrauch Heizen Aktuelles Jahr-1") is None
    assert state_class("EEE-H 03:00 - 04:00") is None
    assert state_class("7.", "Vitovalor_Historie_EEE_FCU_vor_monat_07") is None
    assert state_class("Solar Wärmemenge") == "total"


def test_seconds_are_not_divided_and_still_called_seconds():
    ev = _ev("NRF_Dauer_M1Auf", 0x087A, "Sec2Hour", 4, unit="s", name="Zustanddauer des Digitalausgangs in Sekunden")
    platform, lines = emit_entity(fix_row(ev), "full")
    assert platform == "sensor"
    assert "  converter: noconv" in lines
    assert '  unit_of_measurement: "s"' in lines
    assert "  state_class: measurement" in lines


def test_what_is_left_of_a_time_is_no_counter():
    def state_class(name):
        lines = emit_entity(_ev("X", 0x1940, "Sec2Hour", 4, unit="h", name=name, name_de=name), "full")[1]
        return next(ln.split(": ")[1] for ln in lines if "state_class" in ln)

    assert state_class("Restlaufzeit Partybetrieb A1M1") == "measurement"
    assert state_class("Betriebsstunden Brenner Stufe 1") == "total_increasing"
