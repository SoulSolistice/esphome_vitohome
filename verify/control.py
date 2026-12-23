"""Whether raw.py's gate can fail: errors planted in a copy of the committed
catalogs, each of which it has to name, and nothing else.

    VITOSOFT_DATA=<export> python verify/control.py
"""

import os
import pathlib
import re
import shutil
import sys
import tempfile

import raw

# (what, catalogs, entity id, pattern inside its block, replacement)
PLANTS = (
    ("address", "vscotho1_72", "TiefpassTemperaturwert_KTS", r"address: 0x0810", "address: 0x0812"),
    ("scale", "vscotho1_72", "TiefpassTemperaturwert_ATS", r"converter: div10", "converter: div2"),
    ("scale 1000 times", "puffermgm", "nvoNodeOATemp", r"multiply: 0.01", "multiply: 10"),
    ("sign", "vitotwingw_bati", "Vitotwin_1300_Aussentemperatur", r"\n    signed: true[^\n]*", ""),
    ("sign of a temperature", "vscotho1_72", "Neptun_Temperatur_STRS1", r"\n    signed: true[^\n]*", ""),
    ("byte", "vscotho1_72", "InternePumpeDrehzahl", r"byte_offset: 1", "byte_offset: 0"),
    ("bit", "vscotho1_72", "GWG_Flamme", r"bit_mask: 0x20", "bit_mask: 0x10"),
    ("block length", "cu401b_a", "WPR3_Aussentemperatur", r"length: 3\n", "length: 2\n"),
    ("limit", "vscotho1_72", "BedienRTSolltemperaturA1M1", r"max_value: \d+", "max_value: 99"),
    ("limit back in raw units", "cu401b_s", "WPR_HK1_Neigung_Heizkennlinie", r"max_value: 3.5", "max_value: 35"),
    ("step", "cu401b_s", "WPR_HK2_Neigung_Heizkennlinie", r"step: 0.1", "step: 0.0001"),
    ("hot gas limit", "cu401b_a", "WPR_Verdichter2_Heissgastemp_Grenzwert", r"max_value: 140", "max_value: 1400"),
    ("option", "vscotho1_72", "BedienteilBA_GWGA1", r"options:\n      0x00: ", "options:\n      0x77: "),
    ("switch value", "cu401b_g", "WPR3_WW_Einmal", r"\n    address:", "\n    on_value: 2\n    address:"),
    ("read-only row made writable", "vscotho1_72", "TiefpassTemperaturwertWW1", None, None),
    ("program over a setpoint", "vscotho1_72", "schaltzeit_a1m1_hk_mo", r"address: 0x2000", "address: 0x2306"),
    ("program day", "cu401b_a", "nku_tagesprogramm_hk1_di", r"address: 0x9208", "address: 0x9209"),
    ("fault record", "vscotho1_72", "fehler_05", r"address: 0x752B", "address: 0x752C"),
    ("climate setpoint", "vscotho1_72", "vitohome_hk1", r"max_temperature: 37", "max_temperature: 60"),
    ("climate preset", "vscotho1_72", "vitohome_hk2", r"write: 0x04", "write: 0x44"),
    ("water heater range", "vscotho1_72", "vitohome_dhw", r"max_temperature: 95", "max_temperature: 99"),
    ("part of a value", "gwg_vbem_00", "vitohome_burner_hours", r"address: 0x0018", "address: 0x0068"),
    ("factor of a part", "gwg_vbem_03", "vitohome_burner_hours", r"factor: 100", "factor: 1000"),
    (
        "switch turned round",
        "vscotho1_72",
        "K8A_KonfiAnzeigebedingungenAktiv",
        r"on_value: 0xAF.*\n    off_value: 0xB0",
        "on_value: 0xB0\n    off_value: 0xAF",
    ),
    ("flag turned round", "vscotho1_70", "GWG_Flamme", r"\n    address:", "\n    filters:\n      - invert:\n    address:"),
    ("unit", "vscotho1_70", "TiefpassTemperaturwert_ATS", r'unit_of_measurement: "°C"', 'unit_of_measurement: "K"'),
    ("name", "vscotho1_70", "BedienRTSolltemperaturA1M1", r'name: "[^"]*"', 'name: "Outside temperature"'),
    ("option text", "vscotho1_70", "BedienteilBA_GWGA1", r'0x01: "[^"]*"', '0x01: "Standby"'),
    ("yes and no", "cu401b_s", "WPR_Anlagenkonfig_Schwimmbad", r"= Yes; off (\S+) = No", "= No; off 0x00 = Yes"),
    (
        "preset does another thing",
        "vscotho1_70",
        "vitohome_hk2",
        r"write: 0x00, read: \[0x00\]",
        "write: 0x02, read: [0x02]",
    ),
    ("preset mode", "vscotho1_70", "vitohome_hk1", r'read: \[0x00\], mode: "off"', 'read: [0x00], mode: "heat"'),
    (
        "water heater's temperature",
        "vscotho1_70",
        "vitohome_dhw",
        r"return id\(\w+\)\.state;",
        "return id(TiefpassTemperaturwert_ATS).state;",
    ),
    ("fault text", "vscotho1_70", "letzter_fehler", r"\n      0x10: \"[^\"]*\"", '\n      0x10: "No fault"'),
    ("state of another circuit", "vscotho1_72", "NRx_PartybetriebM2_D", r"state_address: 0x3303", "state_address: 0x2303"),
    (
        "state the unit does not have",
        "v200ko2b",
        "NRx_PartybetriebM2_D",
        r"\n    length:",
        "\n    state_address: 0x3303\n    length:",
    ),
    ("climate of another circuit", "vscotho1_200", "vitohome_hk2", r"target_address: 0x3306", "target_address: 0x2306"),
    ("mode of another circuit", "vscotho1_200", "vitohome_hk3", r"address: 0x4323", "address: 0x2323"),
    (
        "a key nobody compares",
        "vscotho1_200",
        "TiefpassTemperaturwert_ATS",
        r"\n    length:",
        "\n    response_delay: 5\n    length:",
    ),
    ("fault text of a chip", "gfa/chip_24", "chip_24", r'0x01: "[^"]*"', '0x01: "Everything is fine"'),
    ("companion on another entity", "gfa/chip_21", "chip_21", r"extend gfa_fehler_02", "extend fehler_02"),
    ("width of an option", "bess", "BatteryEnergyStorageSystem_StorageMode", r"byte_length: 2", "byte_length: 1"),
    ("kind of a text", "cu401b_a", "WPR3_Beschriftung_HK1", r"type: utf16", "type: ascii"),
    ("a text as bytes", "cu401b_a", "HWHerstellNrRegelung", r"type: ascii", "type: raw"),
    (
        "options over a scaled value",
        "v200co1x",
        "NRP_SM1_Sensor_7",
        r"    converter: div10",
        '    type: enum\n    options:\n      0x08: "Flash programming"',
    ),
    (
        "setting always shown is hidden",
        "vscotho1_90.setup",
        "TiefpassTemperaturwert_ATS",
        r'"ids":\[',
        '"ids":["TiefpassTemperaturwert_ATS",',
    ),
    (
        "solar is not hidden",
        "vscotho1_200.setup",
        "SM1_Solarpumpe_Drehzahl",
        r'"SM1_Solarpumpe_Drehzahl"',
        '"SM1_K00_Einschalt_KKPumpe"',
    ),
    (
        "name of a setting",
        "vscotho1_72.setup",
        "K54_Solar",
        r'"name":"\(54\) Solar control unit"',
        '"name":"(55) Solar control unit"',
    ),
    ("bit of a setting", "vscotho1_70.setup", "K54_Solar", r'"probe":"7754/1","offset":0', '"probe":"7755/1","offset":0'),
    ("no look at the status", "v200co1x", "NRP_Temperaturwert_AGTS", r"\n    status_offset: 24", ""),
    (
        "climate on the reduced setpoint",
        "vscotho1_200_11",
        "vitohome_hk2",
        r"target_address: 0x3306",
        "target_address: 0x3307",
    ),
    ("fault slot read as memory", "cu401b_a", "fehler_10_wpr3", r"\n    access: rpc[^\n]*", ""),
    ("states as bytes", "vscotho1_90", "VSKO_Scot_CES_P80", r"type: enum", "type: raw"),
    ("length of a text", "vscotho1_90", "Beschriftung_HK1", r"length: 42", "length: 43"),
    ("part of a block written alone", "vscotho1_70", "Neptun_HKP2", r"\n    byte_offset: 0", ""),
    ("a finding's reading", "cu401b_s", "VH_WPR_B800_Strom_Heizen", r"prefix: \[0x02", "prefix: [0x03"),
    ("name without a text", "vscothc2_40", "GWG_KM_Sachnr_EA1", r'name: "[^"]*"', 'name: "Outside temperature"'),
    (
        "hours called seconds",
        "vscotho1_72",
        "BetriebsstundenBrenner1",
        r'unit_of_measurement: "h"',
        'unit_of_measurement: "s"',
    ),
    ("circuit left out of a name", "vscotho1_72", "VorlauftemperaturM3", r"Flow temperature M3", "Flow temperature"),
    ("circuit in a name", "vscotho1_200", "KC5_KonfiMinimalbegrenzungM2", r"limit M2", "limit A1M1"),
    ("code in a name", "vscotho1_200", "KFB_KonfiDauerUeberhoehungVTSollM2_GWG2010", r'name: "\(FB\)', 'name: "(FA)'),
    ("address in a name", "vscotho1_72", "SM1_K26_Pendelladung", r"address 0xCF19", "address 0xCF29"),
    ("circuit behind a name", "vscotho1_72", "KD6_GWG_HKP2_Funktion_ExtSperren", r"\(HC2\)", "(HC1)"),
    ("number behind a name", "vscotho1_72", "RF_TeilnehmerInfo_4_Pegel", r"subscriber 4", "subscriber 3"),
    ("word behind a name", "cu401b_a", "WPR_RelaisZyklen_Verdichter1", r"switching cycles", "hours run"),
    ("name of a program", "vscotho1_200", "schaltzeit_a1m1_ww_di", r'name: "[^"]*"', 'name: "Outside temperature"'),
    ("day of a program", "vscotho1_200", "schaltzeit_a1m1_zp_mi", r"Wednesday", "Sunday"),
    (
        "name of a heat pump's program",
        "vbc700_aw",
        "wpr_tagesprogramm_hk1_mi",
        r'name: "[^"]*"',
        'name: "Frost protection off"',
    ),
    ("name of a fault slot", "vscotho1_200", "gfa_fehler_07", r'name: "[^"]*"', 'name: "Outside temperature history"'),
    ("number of a fault slot", "vscotho1_200", "fehler_05", r"Fault 05", "Fault 06"),
    ("name of a climate", "vscotho1_200", "vitohome_hk1", r"Heating circuit 1", "Heating circuit 2"),
    ("name of a composite", "gwg_vbem_21", "vitohome_burner_hours", r'name: "[^"]*"', 'name: "Frost protection off"'),
    (
        "a text key as a state",
        "cu401b_a",
        "WPR_GueltBetriebsmodus_HK1",
        r'0x01: "[^"]*"',
        '0x01: "@@viessmann.eventvaluetype.X~1"',
    ),
    ("a procedure's parameter", "cu401b_a", "WPR3_Konfi_FunktionNeustart", r"prefix: \[0x15\]", "prefix: [0x16]"),
)


def edit(path: pathlib.Path, ident: str, pattern: str, new: str) -> bool:
    """Replaces the first match inside the entity's block; a companion is one,
    and so is a setup file."""
    if path.parent.name == "gfa" or path.suffix == ".json":
        text = path.read_text(encoding="utf-8")
        path.write_text(re.sub(pattern, lambda _m: new, text, count=1), encoding="utf-8", newline="\n")
        return re.search(pattern, text) is not None
    blocks = re.split(r"(?m)^(?=  - platform: )", path.read_text(encoding="utf-8"))
    for n, block in enumerate(blocks):
        if f"\n    id: {ident}\n" in block and re.search(pattern, block):
            blocks[n] = re.sub(pattern, lambda _m: new, block, count=1)
            path.write_text("".join(blocks), encoding="utf-8", newline="\n")
            return True
    return False


def move_to_number(path: pathlib.Path, ident: str) -> bool:
    """Turns a sensor into a number, as if its row were writable."""
    blocks = re.split(r"(?m)^(?=  - platform: )", path.read_text(encoding="utf-8"))
    for n, block in enumerate(blocks):
        if f"\n    id: {ident}\n" in block:
            keep = re.findall(r"(?m)^(?:  - platform|    (?:name|id|address|length|converter|signed)): .*\n", block)
            number = "".join(keep) + "    min_value: 0\n    max_value: 90\n    step: 1\n\n"
            rest = block[block.index("\n\n") + 2 :] if "\n\n" in block else ""
            text = "".join([*blocks[:n], rest, *blocks[n + 1 :]])
            path.write_text(text.replace("\nnumber:\n", f"\nnumber:\n{number}", 1), encoding="utf-8", newline="\n")
            return True
    return False


def main() -> int:
    data = os.environ.get("VITOSOFT_DATA") or sys.exit("set VITOSOFT_DATA to the Vitosoft export")
    pickle = raw.raw_pickle(data)
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = pathlib.Path(tmp_name)
        copy = tmp / "catalogs"
        shutil.copytree(raw.CATALOGS / "en", copy / "en")
        raw.LANGS = ("en",)
        planted = {}
        for what, catalog, ident, pattern, new in PLANTS:
            path = copy / "en" / (f"{catalog}.json" if catalog.endswith(".setup") else f"{catalog}.yaml")
            done = move_to_number(path, ident) if pattern is None else edit(path, ident, pattern, new)
            if done:
                planted[ident, catalog.partition("/")[0].removesuffix(".setup")] = what
            else:
                print(f"FAIL  nothing to plant: {what}, {catalog} {ident}")
        results = raw.compare(pickle, copy, tmp)
    where = {}  # difference -> the catalogs that show it
    for cls, items in results["en"]["found"].items():
        for token, eid, text in items:
            where.setdefault((cls, eid, text), set()).add(token.lower())
    have, want = raw.differences(results), raw.read_expected()
    named = {}  # (datapoint, catalog), or (datapoint, "") where an expected difference is gone
    for key in have.keys() | want.keys():
        n, m = have.get(key, [0])[0], want.get(key, [0])[0]
        if n != m:
            cls, eid, text = key
            for catalog in where[key] if n > m == 0 else [""]:
                named.setdefault((eid, catalog), f"{cls}: {text}")
    found = {(i, c): named.get((i, c)) or named.get((i, "")) for i, c in planted}
    for (ident, catalog), what in planted.items():
        text = found[ident, catalog]
        print(f"{'named ' if text else 'MISSED'}  {what}, {catalog} {ident}: {(text or '')[:120]}")
    idents = {i for i, _c in planted}
    # Ten fault slots share one list of texts.
    extra = [k for k in named if k not in planted and not (k[0] in idents and not k[1]) and not k[0].startswith("fehler_")]
    print("".join(f"FAIL  named without a plant: {k} {named[k][:200]}\n" for k in sorted(extra)), end="")
    good = len(planted) == len(PLANTS) and all(found.values()) and not extra
    hits = sum(map(bool, found.values()))
    print(f"{'ok' if good else 'FAIL'}  control: {hits} of {len(PLANTS)} planted errors named, {len(extra)} other")
    return not good


if __name__ == "__main__":
    sys.exit(main())
