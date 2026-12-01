"""The device listing (scripts/vitocatalog/devices.toml): protocols per device id.

python -m pytest tests/unit/test_device_listing.py -q
"""

import json
import os
import sys

import pytest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SCRIPTS = os.path.join(_REPO_ROOT, "scripts")
for _p in (_SCRIPTS, _REPO_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from vitocatalog import devices  # noqa: E402
from vitocatalog.identify import _dump_resolve_index  # noqa: E402


def test_the_committed_listing_loads():
    listing = devices.load()
    assert listing["20CB"]["protocols"] == ["P300", "KW"]
    assert listing["20CB"]["confirmed"] == ["P300", "KW"]
    assert listing["2053"]["protocols"] == ["GWG"]
    assert listing["2098"]["protocols"] == ["KW"]
    assert all(entry["source"] for entry in listing.values())


def test_every_listed_id_has_a_catalog_and_a_name():
    with open(os.path.join(_REPO_ROOT, "example", "catalogs", "resolve.json"), encoding="utf-8") as fh:
        idents = json.load(fh)["idents"]
    for key, entry in devices.load().items():
        assert key in idents, f"0x{key} has no catalog"
        assert entry.get("products") or entry.get("controller"), f"0x{key} has no name for the finder's list"


def test_a_guessed_entry_says_so_and_confirms_nothing():
    guessed = {k: v for k, v in devices.load().items() if v["source"] == devices.GUESS}
    assert "20A6" in guessed and "2053" not in guessed
    assert not any("confirmed" in v for v in guessed.values())


def test_the_committed_lookup_carries_the_listing():
    with open(os.path.join(_REPO_ROOT, "example", "catalogs", "resolve.json"), encoding="utf-8") as fh:
        resolve = json.load(fh)
    assert resolve["devices"] == devices.load()


def _row(**over):
    row = {"id": 0x20CB, "protocols": ["P300", "KW"], "source": "openv"}
    row.update(over)
    return row


def test_an_entry_keeps_its_fields_without_the_id():
    out = devices.parse({"device": [_row(controller="HO1", confirmed=["KW"], reports=["#1"])]})
    assert out == {
        "20CB": {"confirmed": ["KW"], "controller": "HO1", "protocols": ["P300", "KW"], "reports": ["#1"], "source": "openv"}
    }


@pytest.mark.parametrize(
    "rows,message",
    [
        ([_row(), _row()], "listed twice"),
        ([_row(protocols=["VS3"])], "protocols must"),
        ([_row(protocols=[])], "protocols must"),
        ([_row(protocols=["KW", "KW"])], "protocols must"),
        ([_row(confirmed=["GWG"], reports=["#1"])], "protocols does not"),
        ([_row(confirmed=["KW"])], "needs the reports"),
        ([_row(confirmed=["KW"], reports=["#1"], source="guess")], "no guess"),
        ([_row(id=0x10000)], "16-bit"),
        ([_row(colour="red")], "unknown field"),
        ([{"id": 1, "protocols": ["KW"]}], "missing source"),
    ],
)
def test_a_bad_entry_is_refused(rows, message):
    with pytest.raises(devices.ListingError, match=message):
        devices.parse({"device": rows})


def test_the_lookup_dump_has_a_devices_block():
    index = {"schema": 2, "idents": {}, "devices": devices.parse({"device": [_row()]}), "tokens": {}}
    dumped = json.loads(_dump_resolve_index(index))
    assert dumped["devices"]["20CB"]["protocols"] == ["P300", "KW"]
