"""Fields Vitosoft defines more than once, with different meanings.

Two definition families can be linked to one device (NRF_* and Ecotronic_* at
Ecotronic 0x570A, WPR3_* and WPR_* on the heat pumps), or two codings to one
bit (GWG BEM 0x05 bit 7). The definition in the device's menus leads and keeps
its writes; the others follow read-only, each naming the lead and what in the
export tells them apart. Variants of one datapoint still fold into one entity.

    python -m pytest tests/unit/test_gen_catalog_alternates.py -q
"""

import os
import sys

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SCRIPTS = os.path.join(_REPO_ROOT, "scripts")
for _p in (_SCRIPTS, _REPO_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from vitocatalog.loader import Catalog  # noqa: E402
from vitocatalog.models import Event, EventValue  # noqa: E402
from vitocatalog.renderer import generate  # noqa: E402


def _ev(eid, name, unit="°C", **over):
    kw = {
        "id": eid,
        "name": name,
        "tech": f"T_{eid}",
        "address": 0x570A,
        "conversion": "NoConversion",
        "access_type": 3,
        "block_length": 1,
        "byte_length": 1,
        "byte_position": 0,
        "bit_length": 0,
        "bit_position": 0,
        "lower": "0",
        "upper": "100",
        "stepping": "1",
        "unit": unit,
        "fc_read": "Virtual_READ",
        "fc_write": "Virtual_WRITE",
        "parameter_type": "Byte",
    }
    kw.update(over)
    return Event(**kw)


def _catalog(events, menus=(), rules=()):
    """*menus*: ids of the events in the device's menu; *rules*: (event id,
    condition event, value) that hide the event when the condition holds."""
    cat = Catalog(
        types={"DEV": "dp1"},
        dp_name={"dp1": "Dev"},
        links={"dp1": [e.id for e in events]},
        raw_events={},
        vlinks={},
        raw_values={},
        access={},
        ident_rows=[
            {"token": "DEV", "ident": 0x20CB, "ext": None, "extt": None, "f0": None, "f0t": None, "error_type": "1"}
        ],
        textmap={},
        groups={"g1": {"path": "DEV~10_Kessel", "dp": "dp1", "order": 0, "parent": "-1"}},
        glinks={eid: [("g1", 0)] for eid in menus},
    )
    cat._events = {e.id: e for e in events}
    condition = _ev("c", "Beschickungsschema", unit="", address=0x5717, tech="Beschickungsschema")
    cat._events["c"] = condition
    cat._values = {"v4": EventValue(enum_address_value=4)}
    cat._rules = {
        "groups": {f"r{n}": {"kind": 2, "parent": "", "group": "", "event": eid} for n, (eid, _c, _v) in enumerate(rules)},
        "conditions": {f"r{n}": [{"event": "c", "value": "v4", "op": 1}] for n, _r in enumerate(rules)},
    }
    return cat


def _generate(cat):
    return generate(cat, "DEV", "full", None, None, emit_device_id=False, emit_error_history=False, protocol="P300")


def _block(out, entity_id):
    lines = out.splitlines()
    at = next(n for n, line in enumerate(lines) if line.strip() == f"id: {entity_id}")
    start = at
    while not lines[start].strip().startswith("- platform"):
        start -= 1
    while start > 0 and lines[start - 1].strip().startswith("#"):
        start -= 1  # the NOTE lines above it
    end = at
    while end < len(lines) and lines[end].strip():
        end += 1
    return "\n".join(lines[start:end])


def test_the_definition_in_the_menus_leads_and_the_other_is_read_only():
    generic = _ev("1", "(0A) Minimaltemperatur", unit="°C", tech="NRF_K0A")
    own = _ev("2", "Brennergrundleistung", unit="%", tech="K0A_Brennergrundleistung")
    out = _generate(_catalog([generic, own], menus=["2"]))
    lead = _block(out, "K0A_Brennergrundleistung")
    assert "platform: vitohome" in lead and "min_value:" in lead  # still a number
    assert "Vitosoft also defines this field as '(0A) Minimaltemperatur' (NRF_K0A)" in lead
    alternate = _block(out, "NRF_K0A")
    assert "min_value:" not in alternate
    assert "only that one is in this device's menus. Read-only" in alternate
    assert "# Fields defined twice: 1 entity is another Vitosoft definition" in out


def test_a_display_rule_is_named_on_the_definition_it_hides():
    a = _ev("1", "Puffertemperatur 3", unit="°C", tech="Puffer3")
    b = _ev("2", "Temperaturanstieg", unit="K", tech="Anstieg")
    out = _generate(_catalog([a, b], menus=["1"], rules=[("1", "c", 4)]))
    assert "Vitosoft hides this one when Beschickungsschema != 4" in _block(out, "Puffer3")


def test_without_a_signal_the_first_leads_and_says_so():
    a = _ev("1", "(19) Raumaufschaltung", unit="", tech="K19")
    b = _ev("2", "(20) Fernbediengerät", unit="", tech="K20")
    out = _generate(_catalog([a, b]))
    assert "min_value:" in _block(out, "K19")
    assert "nothing in the export says which applies. Read-only" in _block(out, "K20")


def test_variants_of_one_datapoint_still_fold():
    a = _ev("1", "Kesseltemperatur", tech="A")
    b = _ev("2", "Kesseltemperatur Soll", tech="B", upper="90")
    out = _generate(_catalog([a, b]))
    assert "id: A" in out and "id: B" not in out
    assert "Fields defined twice" not in out


def test_one_coding_under_two_numberings_folds():
    a = _ev("1", "(00) Anzahl Kessel", unit="", tech="K00_NRP")
    b = _ev("2", "(35) Anzahl Kessel", unit="", tech="K35_NRx")
    out = _generate(_catalog([a, b], menus=["2"]))
    assert "id: K00_NRP" in out and "id: K35_NRx" not in out


def test_the_german_text_tells_two_codings_apart_in_every_language():
    # Decided on the catalog language, the same two rows would be one entity in
    # one catalog and two in the other.
    a = _ev("1", "(19) Room influence", unit="", tech="K19", name_de="(19) Raumaufschaltung")
    b = _ev("2", "(20) Room influence", unit="", tech="K20", name_de="(20) Fernbediengerät")
    out = _generate(_catalog([a, b]))
    assert "id: K19" in out and "id: K20" in out


def test_another_scale_is_another_meaning():
    # 0x571F on V100CC1x: one definition in degrees, one in tens of degrees.
    a = _ev(
        "1", "(1F) Abgastemperatur", tech="K1F_KonfiAbgastemperaturMax10", conversion="Mult10", upper="500", stepping="10"
    )
    b = _ev("2", "(1F) Abgastemperatur max", tech="K1F_NRx_KonfiAbgastemperaturMax", upper="50")
    out = _generate(_catalog([a, b]))
    assert "min_value:" in _block(out, "K1F_KonfiAbgastemperaturMax10")
    assert "Vitosoft also defines this field as" in _block(out, "K1F_NRx_KonfiAbgastemperaturMax")


_STATES = [EventValue(enum_address_value=n, name=t) for n, t in ((0, "Ohne Erweiterung"), (1, "Mit Erweiterung"))]


def test_a_list_of_states_is_no_quantity():
    # 0x7740 on V200CO1x; the texts of one coding number need not be far apart.
    for name in ("(40) Kennung Anschlusserweiterung EA1", "(40) Laufzeit Stellantrieb EA1"):
        runtime = _ev("1", "(40) Laufzeit Stellantrieb", unit="s", tech="K40_Laufzeit")
        module = _ev("2", name, unit="", tech="K40_Kennung", enum_type=True, values=_STATES)
        out = _generate(_catalog([runtime, module]))
        assert "min_value:" in _block(out, "K40_Laufzeit")
        assert "Mit Erweiterung" in _block(out, "K40_Kennung")
        assert "Vitosoft also defines this field as '(40) Laufzeit Stellantrieb'" in _block(out, "K40_Kennung")


def test_a_quantity_with_named_values_still_folds():
    # One datapoint, once with its unit and once with names for two of its values.
    plain = _ev("1", "Feuchtesollwert", unit="%", tech="Feuchte")
    named = _ev("2", "AZB Feuchtesollwert", unit="", tech="AZB_Feuchte", enum_type=True, values=_STATES)
    out = _generate(_catalog([plain, named]))
    assert "id: Feuchte" in out and "id: AZB_Feuchte" not in out


def test_variants_with_other_borders_share_the_range_both_allow():
    # 0x5737: 0..127 in one definition of the maximum system flow temperature, 20..127 in the other.
    a = _ev("1", "Vorlaufmaximal-begrenzung Anlage", tech="K37_Konfi_VTMaxKaskade", lower="0", upper="127")
    b = _ev("2", "(37) Vorlaufmaximalbegrenzung Anlage", tech="K37_KonfiVTMaxKaskade", lower="20", upper="127")
    out = _generate(_catalog([a, b]))
    assert "id: K37_KonfiVTMaxKaskade" not in out
    number = _block(out, "K37_Konfi_VTMaxKaskade")
    assert "min_value: 20\n" in number and "max_value: 127\n" in number
    assert "Vitosoft has 0..127 here and 20..127 (K37_KonfiVTMaxKaskade) for the same field" in number


def test_one_coding_with_two_texts_and_ranges_is_two_definitions():
    # 0x5705: "(05) Differenztemperatur Kessel" 0..40 and "(05) Brennerkennlinie" 0..99.
    a = _ev("1", "(05) Differenztemperatur Kessel", unit="%", tech="K05_KonfiDTK", upper="40")
    b = _ev("2", "(05) Brennerkennlinie", unit="%", tech="K05_KonfiBrennerkennlinie", upper="99")
    out = _generate(_catalog([a, b]))
    assert "max_value: 40\n" in _block(out, "K05_KonfiDTK")
    assert "Read-only" in _block(out, "K05_KonfiBrennerkennlinie")
