"""The committed catalogs carry the same entities in every language.

Only names, option labels and fault texts differ between example/catalogs/de
and .../en: a unit's entities, and above all which procedures are live buttons,
must not depend on the language picked.

    python -m pytest tests/unit/test_catalog_languages.py -q
"""

from pathlib import Path
import re

import pytest

_CATALOGS = Path(__file__).resolve().parents[2] / "example" / "catalogs"
_ID = re.compile(r"^(\s*(?:#\s*)?)id: (\S+)$")


def _entities(path):
    """(section, id, live) of every entity, a commented-out one not live."""
    section, out = "", []
    for line in path.read_text(encoding="utf-8").splitlines():
        if re.match(r"^(# )?[a-z_]+:$", line):
            section = line.strip("# :")
        elif m := _ID.match(line):
            out.append((section, m.group(2), "#" not in m.group(1)))
    return out


def test_german_and_english_carry_the_same_entities():
    german = {p.name: p for p in (_CATALOGS / "de").glob("*.yaml")}
    english = {p.name: p for p in (_CATALOGS / "en").glob("*.yaml")}
    assert german.keys() == english.keys()
    differ = [name for name in sorted(german) if _entities(german[name]) != _entities(english[name])]
    assert not differ


_YES = re.compile(
    r"(\d+ *[:=]? *)?(ja|yes|ein|on|aktiv|active|enabled|freigegeben|vorhanden|available|mit .*|with .*)", re.IGNORECASE
)
_NO = re.compile(
    r"(\d+ *[:=]? *)?(nein|no|aus|off|inaktiv|disabled|gesperrt|blocked|(do )?not .*|nicht .*|ohne .*|without .*)",
    re.IGNORECASE,
)


def _states(path):
    """(id, value) -> what the catalog calls it, for options and switches."""
    out = {}
    for block in re.split(r"(?m)^  - platform: vitohome\n", path.read_text(encoding="utf-8")):
        if not (ident := re.search(r"(?m)^    id: (\S+)", block)):
            continue
        for value, label in re.findall(r'(?m)^      (0x[0-9A-F]+): "([^"]*)"', block):
            out[ident[1], int(value, 16)] = label
        for value, label in re.findall(r"(?m)^    o(?:n|ff)_value: (0x[0-9A-F]+)  # (.*)$", block):
            out[ident[1], int(value, 16)] = label
        if states := re.search(r"(?m)^    # on (\S+) = (.*); off (\S+) = (.*?)(?: \(field values\))?$", block):
            out[ident[1], int(states[1], 0)], out[ident[1], int(states[3], 0)] = states[2], states[4]
    return out


@pytest.mark.parametrize("german", sorted((_CATALOGS / "de").glob("*.yaml")), ids=lambda p: p.stem)
def test_no_value_is_yes_in_one_language_and_no_in_the_other(german):
    de, en = _states(german), _states(_CATALOGS / "en" / german.name)
    opposite = {
        k: (de[k], en[k])
        for k in de.keys() & en.keys()
        if any(a.fullmatch(de[k]) and b.fullmatch(en[k]) for a, b in ((_YES, _NO), (_NO, _YES)))
    }
    assert opposite == {}
