"""Names and option texts from service manuals (scripts/vitocatalog/labels.py,
labels.toml).

A label renames an entity or its options for the device tokens it names; the
shared export row stays untouched.

    python -m pytest tests/unit/test_labels.py -q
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

from vitocatalog import labels  # noqa: E402
from vitocatalog.labels import LabelError  # noqa: E402
from vitocatalog.models import Event, EventValue  # noqa: E402
from vitocatalog.transforms import _enum_options  # noqa: E402

_NAME = {"de": "Störungsmeldung", "en": "Fault message"}
_TEXT = {"de": "Brennerstörung 0A: Luftdruck", "en": "Burner fault 0A: air pressure"}


def _ev(tech="GWG_Fehlermeldung", values=None):
    return Event(
        id="1",
        name="Fehlermeldung Regelgerät",
        address=0x3F,
        conversion="NoConversion",
        access_type=1,
        block_length=1,
        byte_length=1,
        byte_position=0,
        bit_length=0,
        bit_position=0,
        tech=tech,
        fc_read="Physical_READ",
        values=values
        if values is not None
        else [
            EventValue(name="a", enum_address_value=0x00, description="Keine Störung", label="No fault"),
            EventValue(name="b", enum_address_value=0x0A, description="Brennerstörung 0A", label="Burner fault 0A"),
            EventValue(name="c", enum_address_value=0x10, description="Kurzschluß", label="Short circuit"),
        ],
    )


def _label(**over):
    entry = {"tech": "GWG_Fehlermeldung", "devices": ["GWG_A"], "source": "manual", **over}
    return labels.parse({"label": [entry]})[0]


@pytest.mark.parametrize("culture", ["de", "en"])
def test_name_and_option_texts_follow_the_catalog_language(culture):
    lab = _label(name=_NAME, options={"0A": _TEXT})
    shared = _ev()
    (ev,) = labels.apply([shared], "GWG_A", [lab], culture)
    assert ev.name == _NAME[culture]
    assert dict(_enum_options(ev, german=culture == "de"))[0x0A] == _TEXT[culture]
    assert dict(_enum_options(ev, german=culture == "de"))[0x10] == ("Kurzschluß" if culture == "de" else "Short circuit")
    assert ev.labelled == "manual"
    assert shared.name == "Fehlermeldung Regelgerät"
    assert shared.values[1].description == "Brennerstörung 0A"


def test_the_source_stands_where_the_label_changes_a_text():
    lab = labels.parse(
        {"label": [{"tech": "GWG_Fehlermeldung", "devices": ["*"], "source": "s", "name": {"de": "Fehler", "en": "Fault"}}]}
    )
    ev = replace(_ev(), name="Fehler")  # the German text, in Vitosoft's English file too
    assert labels.apply([ev], "X", lab, "de")[0].labelled == ""
    assert labels.apply([ev], "X", lab, "en")[0].labelled == "s"


def test_a_value_the_export_lacks_is_added_in_order():
    lab = _label(options={"06": _TEXT})
    (ev,) = labels.apply([_ev()], "GWG_A", [lab], "de")
    assert [v for v, _ in _enum_options(ev, german=True)] == [0x00, 0x06, 0x0A, 0x10]


def test_other_devices_keep_the_export_texts():
    shared = _ev()
    assert labels.apply([shared], "GWG_B", [_label(name=_NAME)], "de") == [shared]


def test_a_label_for_a_datapoint_the_device_lacks_is_refused():
    with pytest.raises(LabelError, match="not on GWG_A"):
        labels.apply([_ev(tech="GWG_Other")], "GWG_A", [_label(name=_NAME)], "de")


@pytest.mark.parametrize(
    ("over", "message"),
    [
        ({}, "needs name or options"),
        ({"name": {"de": "x"}}, "name must be"),
        ({"options": {}}, "non-empty table"),
        ({"options": {"a": _TEXT}}, "two upper-case hex digits"),
        ({"options": {"0A": {"de": "x", "en": ""}}}, "option 0A must be"),
        ({"source": ""}, "non-empty string"),
        ({"evidence": "x", "name": _NAME}, "unknown key"),
        ({"devices": [], "name": _NAME}, "non-empty list"),
    ],
)
def test_malformed_labels_are_refused(over, message):
    entry = {"tech": "GWG_Fehlermeldung", "devices": ["GWG_A"], "source": "manual", **over}
    with pytest.raises(LabelError, match=message):
        labels.parse({"label": [entry]})


def test_two_labels_for_one_datapoint_on_one_device_are_refused():
    a = {"tech": "GWG_Fehlermeldung", "devices": ["GWG_A"], "source": "m", "name": _NAME}
    b = {"tech": "GWG_Fehlermeldung", "devices": ["GWG_B", "GWG_A"], "source": "m", "name": _NAME}
    with pytest.raises(LabelError, match="both name GWG_Fehlermeldung on GWG_A"):
        labels.parse({"label": [a, b]})


def test_the_committed_labels_load_and_reach_the_catalogs():
    loaded = labels.load()
    assert loaded
    for lang, name in (("de", "Störungsmeldung"), ("en", "Fault message")):
        with open(os.path.join(_REPO_ROOT, "example", "catalogs", lang, "gwg_vbes_03.yaml"), encoding="utf-8") as fh:
            text = fh.read()
        assert f'name: "{name}"\n    id: GWG_Fehlermeldung' in text
        assert "# texts: service manuals Vitodens 200 WB2" in text
        assert "      0x06: " in text


def test_one_label_can_name_several_datapoints_on_every_device():
    entry = {"tech": ["GWG_Fehlermeldung", "Elsewhere"], "devices": ["*"], "source": "m", "name": _NAME}
    loaded = labels.parse({"label": [entry]})
    assert [lab.tech for lab in loaded] == ["GWG_Fehlermeldung", "Elsewhere"]
    # A device without the other datapoint is no error.
    assert labels.apply([_ev()], "ANY_DEVICE", loaded, "en")[0].name == _NAME["en"]


def test_a_label_for_every_device_leaves_no_room_for_a_second():
    every = {"tech": "GWG_Fehlermeldung", "devices": ["*"], "source": "m", "name": _NAME}
    one = {**every, "devices": ["GWG_A"]}
    for pair in ([every, one], [one, every]):
        with pytest.raises(LabelError, match="both name GWG_Fehlermeldung"):
            labels.parse({"label": pair})
    with pytest.raises(LabelError, match="every device and single ones"):
        labels.parse({"label": [{**every, "devices": ["*", "GWG_A"]}]})
