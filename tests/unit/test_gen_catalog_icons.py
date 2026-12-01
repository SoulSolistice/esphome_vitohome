"""Default icons from the Vitosoft token (constants.ICON_RULES), for entities
without a device_class.

    python -m pytest tests/unit/test_gen_catalog_icons.py -q
"""

import os
import re
import sys

import pytest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SCRIPTS = os.path.join(_REPO_ROOT, "scripts")
for _p in (_SCRIPTS, _REPO_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from vitocatalog.transforms import _default_icon  # noqa: E402


@pytest.mark.parametrize(
    "tech,icon",
    [
        ("HK_PumpenzustandA1M1", "mdi:pump"),
        ("DigitalAusgang_Brenner", "mdi:fire"),
        ("Brennerstarts", "mdi:counter"),
        ("BedienteilBA_GWGA1", None),
        ("BetriebsartA1M1", "mdi:thermostat"),
        ("Uhrzeit_Stunden", "mdi:clock-outline"),
        ("K2F_KonfiEntlueftung", "mdi:cog-outline"),
        ("GWG_KM_Sachnr_Mischer_HK2", "mdi:identifier"),
        ("Neigung_HeizkennlinieA1M1", "mdi:chart-bell-curve-cumulative"),
        ("TiefpassTemperaturwert_ATS", None),
    ],
)
def test_the_token_picks_the_icon(tech, icon):
    assert _default_icon(tech) == icon


def test_an_entity_with_a_device_class_keeps_home_assistants_icon():
    with open(os.path.join(_REPO_ROOT, "example", "catalogs", "de", "vscotho1_72.yaml"), encoding="utf-8") as fh:
        text = fh.read()
    both = [b for b in re.split(r"\n[ \t]*\n", text) if "device_class:" in b and "icon:" in b and "vitohome" in b]
    assert not both


def test_the_english_catalog_has_the_same_icons():
    def icons(lang):
        with open(os.path.join(_REPO_ROOT, "example", "catalogs", lang, "vscotho1_72.yaml"), encoding="utf-8") as fh:
            return re.findall(r"icon: (\S+)", fh.read())

    assert icons("de") == icons("en")
