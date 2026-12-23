"""Datapoints that exist once per compressor or heating circuit have one scale
and one range in the committed catalogs, and none offers a value its quantity
cannot have. Vitosoft gives some of them in raw units, on one circuit or on all
(vitocatalog/row_fixes.py): a limit ten times too high writes a value the unit's
own menu would refuse.

    python -m pytest tests/unit/test_catalog_siblings.py -q
"""

from collections import defaultdict
import pathlib
import re

import pytest

_CATALOGS = pathlib.Path(__file__).resolve().parents[2] / "example" / "catalogs"
_SIBLING = re.compile(r"(Verdichter|_HK|A1M1|M2|M3)\d?")

# Quantity, by technical name -> the largest value a number may offer.
_CEILINGS = {
    r"Neigung_\w*kennlinie": 4,  # slope of a heating or cooling curve
    r"Totband_\w*Mischer": 3,  # K
    r"Tastband_\w*Mischer": 40,  # K
    r"Heissgastemp": 150,  # degC
    r"Hochdruck_Grenzwert": 50,  # bar
    r"Niederdruck_Grenzwert": 10,  # bar
    r"Ueberhitzungssollwert|EVI_Ueberhitzungstemp|Verdichterdifferenz_EVI": 25.5,  # K
    r"Temp_Abtaubeginn|Niveau_extWEMischer|Hysterese_Pumpenknick": 20,  # degC, K, K
    r"Temp_Abtauende": 70,  # degC
}


def _numbers(path):
    """id -> (converter, min, max) of the numbers in a catalog."""
    out = {}
    for block in re.split(r"(?m)^  - platform: vitohome\n", path.read_text(encoding="utf-8")):
        fields = dict(re.findall(r"(?m)^    (\w+): (\S+)", block))
        if "max_value" in fields:
            out[fields["id"]] = (fields.get("converter"), float(fields["min_value"]), float(fields["max_value"]))
    return out


@pytest.mark.parametrize("path", sorted(_CATALOGS.glob("??/*.yaml")), ids=lambda p: f"{p.parent.name}-{p.stem}")
def test_siblings_share_one_scale_and_no_number_leaves_its_range(path):
    numbers = _numbers(path)
    groups = defaultdict(dict)
    for ident, number in numbers.items():
        groups[_SIBLING.sub("#", ident)][ident] = number
    assert [g for g in groups.values() if len(set(g.values())) > 1] == []
    for pattern, ceiling in _CEILINGS.items():
        above = {i: n for i, n in numbers.items() if re.search(pattern, i) and n[2] > ceiling}
        assert above == {}, pattern


def test_every_ceiling_meets_a_datapoint():
    idents = set()
    for path in (_CATALOGS / "en").glob("*.yaml"):
        idents |= set(_numbers(path))
    assert [p for p in _CEILINGS if not any(re.search(p, i) for i in idents)] == []
