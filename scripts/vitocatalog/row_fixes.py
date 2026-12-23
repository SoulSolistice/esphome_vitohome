"""Rows of the export that contradict the rows beside them.

Some rows give limits and step in raw units although their conversion scales the
value: the second compressor's hot gas limit is Div10 with 1000..1400, the first
one's Div10 with 100..140. Taken as they stand, a number would write ten times
the limit. Others leave out the conversion and show tenths as whole units: a
mixer's active zone of 20..400 K on one circuit, 2..40 K on the next.

Each entry says what shows it: the datapoint it agrees with once read this way
(`like`), or a reason. Where a reason rests on what the quantity can be, the
export has no scaled row for it; what the entity writes stays inside the row's
raw limits either way.
"""

from dataclasses import dataclass, replace

from .models import Event

_SCALE = {"NoConversion": 1.0, "Div10": 0.1, "Mult5": 5.0}


@dataclass(frozen=True)
class RowFix:
    # The conversion and the upper border of the contradicting row. A row with
    # others is left alone: an export that corrects it must not be scaled again.
    has: str
    upper: str
    like: str = ""
    reason: str = ""
    conversion: str = ""  # instead of the row's own
    raw_limits: bool = True  # limits and step are raw values


def _tenths(upper: str, like: str = "", reason: str = "") -> RowFix:
    """A row without a conversion whose raw value is in tenths."""
    return RowFix("NoConversion", upper, like, reason, "Div10")


_SEP = "WPR_SepNCKreis_NatCooling_"
_CIRCUITS = (1, 2, 3)

ROW_FIXES = {
    # Limits in raw units on a scaled row.
    **{f"WPR_HK{n}_Neigung_Heizkennlinie": RowFix("Div10", "35", f"{_SEP}Neigung_Kuehlkennlinie") for n in _CIRCUITS},
    **{
        f"WPR_Verdichter2_{name}": RowFix("Div10", upper, f"WPR_Verdichter1_{name}")
        for name, upper in (
            ("Heissgastemp_Grenzwert", "1400"),
            ("Hochdruck_Grenzwert_Absolutdruck", "500"),
            ("MOP_Grenzwert", "190"),
            ("Niederdruck_Grenzwert", "100"),
            ("Niederdruck_Hysterese", "20"),
            ("Temp_Abtaubeginn", "200"),
            ("Temp_Abtauende", "700"),
            ("Ueberhitzungssollwert", "255"),
            ("Ueberhitzungstemp_Grenzwert", "500"),
            ("max_t_primaer_ein_wp", "500"),
            ("min_t_primaer_ein_wp", "200"),
        )
    },
    "NRF_K80_KonfiFehlerDelay": RowFix("Mult5", "199", "K80_KonfiFehlerDelay"),
    # No conversion, though the raw value is in tenths.
    **{f"WPR_HK{n}_Neigung_Kuehlkennlinie": _tenths("35", f"{_SEP}Neigung_Kuehlkennlinie") for n in _CIRCUITS},
    **{f"WPR_HK{n}_Tastband_NCMischer": _tenths("400", f"{_SEP}Tastband_Mischer") for n in _CIRCUITS},
    **{f"WPR_HK{n}_Totband_NCMischer": _tenths("30", f"{_SEP}Totband_Mischer") for n in _CIRCUITS},
    "WPR_extWE_Tastband_extWEMischer": _tenths("400", "WPR_HK1_Tastband_HKMischer"),
    "WPR_extWE_Totband_extWEMischer": _tenths("30", "WPR_HK1_Totband_HKMischer"),
    "WPR_Verdichter1_Temp_Abtaubeginn": _tenths("200", "WPR_Verdichter2_Temp_Abtaubeginn"),
    "WPR_Verdichter1_Niederdruck_Grenzwert_AW": _tenths("100", "WPR_Verdichter1_Niederdruck_Grenzwert"),
    "WPR_Verdichter1_Sollwert_EVI_Ueberhitzungstemp": _tenths("255", "WPR_Verdichter2_Sollwert_EVI_Ueberhitzungstemp"),
    "WPR_Verdichter1_Sollwert_Heissgastemp_EVI": _tenths("1500", "WPR_Verdichter2_Sollwert_Heissgastemp_EVI"),
    "WPR_Verdichter2_Alarm_Hochdruck_Totband": _tenths("200", "WPR_Verdichter1_Alarm_Hochdruck_Totband"),
    "WPR_Anlagenkonfig_Wertebereich0_10V": _tenths("1000", reason="its Vitosoft text says 800 is 80.0 degC"),
    "K17_KonfiKrModBrenner": _tenths("255", reason="its Vitosoft text says 0..255 is 0..25.5 %/K"),
    "WPR_Solaranlage_Hysterese_Pumpenknick": _tenths(
        "200", reason="its default 35 lies between the solar pump's 3 K off and 7 K on"
    ),
    "WPR_extWE_Niveau_extWEMischer": _tenths("200", reason="no flow temperature rises by 200 K"),
    **{
        f"WPR_Verdichter{n}_Totband_Verdichterdifferenz_EVI": _tenths("255", reason="no dead band is 255 K wide")
        for n in (1, 2)
    },
    # Limits in the converted unit, another conversion than the row beside it.
    "WPR_Verdichter2_differenz_verdampfer_wp": RowFix(
        "NoConversion", "30", "WPR_Verdichter1_differenz_verdampfer_wp", conversion="Div10", raw_limits=False
    ),
    "WPR_HK2_Integralanteil_raumregler": RowFix(
        "Div10", "1000", "WPR_HK1_Integralanteil_raumregler", conversion="NoConversion", raw_limits=False
    ),
}


# Rows without a conversion whose borders look like tenths, but nothing in the
# export settles it: a compressor of 600 Hz, a fan voltage of 100 V. They stay
# as they are, with a note.
UNSETTLED = frozenset(
    {
        "WPR3_Kaeltekreis_54C0_Max_Verd_Kuehlen",
        "WPR3_Kaeltekreis_54C1_Max_Verd_Kuehlen",
        "WPR3_Kaeltekreis_54C2_Max_Verd_Silent",
        "WPR3_Kaeltekreis_54C4_Min_Verd_Heizen",
        "WPR3_Kaeltekreis_54C5_Min_Verd_Kuehlen",
        "WPR3_Kaeltekreis_54C6_Min_Verd_Silent",
        "WPR3_Lueftung_7D27",
        "WPR3_Lueftung_7D43",
        "WPR3_Lueftung_7D58",
        "WPR3_Lueftung_7D71",
    }
)


# Settings Vitosoft gives only the value for off. What else a unit takes there is
# a guess from the rows beside them, so they are read, not written.
READ_ONLY = frozenset({"WPR3_PV_Schwimmbad"})

# Rows without a unit, and the row beside them that has it.
UNIT_LIKE = {"NRP_SM1_Sensor_7": ("°C", "ecnUnit.Grad C", "NRP_SM1_Sensor_10")}


def fix_row(ev: Event) -> Event:
    """*ev* as its ROW_FIXES entry reads it, with a row_note; else unchanged
    but for a unit, a write it does not get, or the note on an UNSETTLED row."""
    if ev.conversion == "Sec2Hour" and ev.unit == "s":
        # "Status duration of the digital output in seconds", converted to hours
        # and labelled seconds. What is converted are seconds.
        return replace(
            ev,
            conversion="NoConversion",
            row_note="Vitosoft has Sec2Hour with the unit s here, read as the seconds they are",
        )
    if ev.tech in READ_ONLY:
        return replace(ev, access_type=1, fc_write="", row_note="read only: Vitosoft lists only 0 (off) as a value")
    if ev.tech in UNIT_LIKE and not ev.unit:
        unit, token, like = UNIT_LIKE[ev.tech]
        return replace(ev, unit=unit, unit_token=token, row_note=f"Vitosoft gives no unit here, {unit} like {like}")
    if ev.tech in UNSETTLED and ev.conversion == "NoConversion":
        note = "the scale is not confirmed: the value may be tenths, so the real one ten times smaller"
        return replace(ev, row_note=note)
    fix = ROW_FIXES.get(ev.tech)
    if fix is None or (ev.conversion, ev.upper) != (fix.has, fix.upper):
        return ev
    conversion = fix.conversion or ev.conversion
    limits = {"lower": ev.lower, "upper": ev.upper, "stepping": ev.stepping}
    if fix.raw_limits:
        limits = {k: f"{float(v) * _SCALE[conversion]:g}" if v else v for k, v in limits.items()}
    row = f"{ev.conversion} {ev.lower}..{ev.upper} step {ev.stepping}"
    why = f"read like {fix.like}" if fix.like else f"read as tenths: {fix.reason}"
    return replace(ev, conversion=conversion, row_note=f"Vitosoft has {row} here, {why}", **limits)
