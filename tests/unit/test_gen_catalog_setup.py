"""Setup data (scripts/vitocatalog/setup.py): the display rules per catalog and
the probe lists per device id, which the setup firmware reads and the catalog
editor evaluates.

    python -m pytest tests/unit/test_gen_catalog_setup.py -q
"""

import json
import os
import sys

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SCRIPTS = os.path.join(_REPO_ROOT, "scripts")
for _p in (_SCRIPTS, _REPO_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from vitocatalog import setup  # noqa: E402
from vitocatalog.loader import Catalog  # noqa: E402
from vitocatalog.models import Event, EventValue  # noqa: E402


def _ev(eid, tech, address, **over):
    kw = {
        "id": eid,
        "name": tech,
        "tech": tech,
        "address": address,
        "conversion": "NoConversion",
        "access_type": 1,
        "block_length": 1,
        "byte_length": 1,
        "byte_position": 0,
        "bit_length": 0,
        "bit_position": 0,
        "fc_read": "Virtual_READ",
    }
    kw.update(over)
    return Event(**kw)


def _catalog():
    scheme = _ev("s", "K00_Schema", 0x7700)
    scheme.values = [EventValue(enum_address_value=v, description=f"{v} Schema") for v in (1, 2, 3)]
    solar = _ev("o", "K54_Solar", 0x7754, bit_length=1, bit_position=7)
    hk2 = _ev("h", "HK2_Temp", 0x3900)
    pump = _ev("p", "Solarpumpe", 0x6552)
    other = _ev("x", "Aussentemperatur", 0x0800)
    events = [scheme, solar, hk2, pump, other]
    cat = Catalog(
        types={"DEV": "dp1"},
        dp_name={"dp1": "Dev"},
        links={"dp1": [e.id for e in events]},
        raw_events={},
        vlinks={},
        raw_values={},
        access={},
        ident_rows=[],
        textmap={},
        groups={
            "m_hk2": {"path": "DEV~20_HK2", "dp": "dp1", "order": 0, "parent": "-1"},
            "m_sub": {"path": "DEV~20_HK2~10_Temps", "dp": "dp1", "order": 0, "parent": "m_hk2"},
            "m_free": {"path": "DEV~30_Info", "dp": "dp1", "order": 0, "parent": "-1"},
        },
        glinks={"h": [("m_sub", 0)], "x": [("m_sub", 0), ("m_free", 0)]},
    )
    cat._events = {e.id: e for e in events}
    cat._values = {"v1": EventValue(enum_address_value=1), "v0": EventValue(enum_address_value=0)}
    cat._rules = {
        # The HK2 menu hides while the scheme is 1 (no second circuit).
        "r1": {"kind": 2, "parent": "", "group": "m_hk2", "event": ""},
        # The solar pump hides while the solar bit is 0.
        "r2": {"kind": 1, "parent": "", "group": "", "event": "p"},
    }
    cat._rules = {
        "groups": cat._rules,
        "conditions": {
            "r1": [{"event": "s", "value": "v1", "op": 0}],
            "r2": [{"event": "o", "value": "v0", "op": 0}],
        },
    }
    entities = {"HK2_Temp": [hk2], "Solarpumpe": [pump], "Aussentemperatur": [other], "K00_Schema": [scheme]}
    return cat, entities


def test_the_sidecar_names_rules_facts_and_hidden_entities():
    cat, entities = _catalog()
    side = setup.sidecar(cat, "DEV", "P300", entities)
    assert side["probes"] == {
        "7700/1": {"address": "7700", "length": 1, "access": ""},
        "7754/1": {"address": "7754", "length": 1, "access": ""},
    }
    assert side["facts"]["K00_Schema"]["options"] == {"1": "1: Schema", "2": "2: Schema", "3": "3: Schema"}
    # Bit 7 MSB-first is the lowest bit.
    assert side["facts"]["K54_Solar"] == {
        "probe": "7754/1",
        "offset": 0,
        "width": 1,
        "shift": 0,
        "mask": 1,
        "name": "K54_Solar",
    }
    assert side["rules"] == {
        "r1": {"all": False, "tests": [["K00_Schema", "==", 1]]},
        "r2": {"all": True, "tests": [["K54_Solar", "==", 0]]},
    }
    hides = {tuple(h["ids"]): [(row["own"], row["menus"]) for row in h["rows"]] for h in side["hides"]}
    # HK2_Temp sits in a submenu of the HK2 menu: the rule above holds for it.
    assert hides[("HK2_Temp",)] == [([], [["r1"]])]
    assert hides[("Solarpumpe",)] == [(["r2"], [])]
    # In a second menu without a rule: never hidden, so not listed.
    assert not any("Aussentemperatur" in ids for ids in hides)
    json.dumps(side)  # serialisable as written


def test_an_entity_keeps_the_rules_of_every_row_it_stands_for():
    cat, entities = _catalog()
    # The same field in a menu of its own rule, as each burner-control chip has it.
    twin = _ev("t", "HK2_Temp_Twin", 0x3900)
    cat._events["t"] = twin
    cat._groups["m_twin"] = {"path": "DEV~21_Twin", "dp": "dp1", "order": 0, "parent": "-1"}
    cat._glinks["t"] = [("m_twin", 0)]
    cat._rules["groups"]["r3"] = {"kind": 1, "parent": "", "group": "m_twin", "event": ""}
    cat._rules["conditions"]["r3"] = [{"event": "o", "value": "v1", "op": 0}]
    side = setup.sidecar(cat, "DEV", "P300", {"HK2_Temp": [entities["HK2_Temp"][0], twin]})
    assert side["hides"] == [{"rows": [{"own": [], "menus": [["r1"]]}, {"own": [], "menus": [["r3"]]}], "ids": ["HK2_Temp"]}]
    # A row without a rule is always shown, and the entity with it.
    del cat._rules["groups"]["r3"]
    assert setup.sidecar(cat, "DEV", "P300", {"HK2_Temp": [entities["HK2_Temp"][0], twin]}) is None


def test_no_rule_no_sidecar():
    cat, entities = _catalog()
    cat._rules = {"groups": {}, "conditions": {}}
    assert setup.sidecar(cat, "DEV", "P300", entities) is None


def test_a_rule_on_an_unreadable_fact_is_left_out():
    cat, entities = _catalog()
    cat._events["s"].fc_read = "KBUS_VIRTUAL_READ"
    side = setup.sidecar(cat, "DEV", "P300", entities)
    assert "r1" not in side["rules"]
    assert "K00_Schema" not in side["facts"]


def test_probe_lists_per_device_and_a_default():
    lists = setup.probe_lists(
        {"20CB": {"7700/1", "2520/1", "7754/1"}, "20C2": {"7700/1", "7776/1"}, "2053": {"eeprom:05/1"}},
        {"20CB": "P300", "20C2": "P300", "2053": "GWG"},
        default_size=1,
    )
    cb = lists["lists"][lists["current"]["20CB"]]
    assert cb == {"device": "20CB", "reads": ["2520/1", "7700/1", "7754/1"]}
    assert lists["current"]["20CB"].startswith("20CB-")
    default = lists["lists"][lists["current"]["any"]]
    assert default == {"device": None, "reads": ["7700/1"]}
    # The id changes with the list, so a published one keeps its meaning.
    other = setup.probe_lists({"20CB": {"7700/1"}}, {"20CB": "P300"})
    assert other["current"]["20CB"] != lists["current"]["20CB"]
    assert json.loads(setup.dump_probe_lists(lists)) == lists


def test_the_committed_lists_fit_the_hub():
    with open(os.path.join(_REPO_ROOT, "example", "catalogs", "probes.json"), encoding="utf-8") as fh:
        probes = json.load(fh)
    for lid, entry in probes["lists"].items():
        assert len(lid) <= 24
        assert 1 <= len(entry["reads"]) <= 200
        for read in entry["reads"]:
            address, length = read.split("/")
            assert ":" not in address and 1 <= int(length) <= 8
    assert all(lid in probes["lists"] for lid in probes["current"].values())
