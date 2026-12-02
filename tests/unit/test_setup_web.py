"""web/setup.js: the finder and editor side of the setup firmware.

The hub encodes the probe outcomes and bytes (setup_probe.h, pinned by
tests/native/proof_setup_probe.cpp: "EoAGAQA"); setup.js decodes them,
evaluates the display rules and writes the setup firmware's YAML.
"""

import json
import os
import shutil
import subprocess

import pytest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SETUP_JS = os.path.join(_REPO_ROOT, "web", "setup.js")
_NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(_NODE is None, reason="node is not installed")

_DRIVER = r"""
const s = require(process.argv[1]);
const call = JSON.parse(require("fs").readFileSync(0, "utf8"));
const out = s[call.fn](...call.args);
const plain = (v) => v instanceof Map ? Object.fromEntries([...v].map(([k, x]) => [k, plain(x)])) :
  Array.isArray(v) ? v.map(plain) : v && typeof v === "object" ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, plain(x)])) : v;
process.stdout.write(JSON.stringify(plain(out) ?? null));
"""


def _call(fn, *args):
    done = subprocess.run(
        [_NODE, "-e", _DRIVER, _SETUP_JS],
        input=json.dumps({"fn": fn, "args": list(args)}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


_READS = ["7700/1", "7754/1", "572E/2", "2520/1", "3520/1"]


def test_the_hub_vector_decodes():
    values = _call("decodeProbeValues", _READS, "EoAGAQA")
    assert values == {
        "7700/1": {"outcome": "answered", "bytes": [6]},
        "7754/1": {"outcome": "refused", "bytes": None},
        "572E/2": {"outcome": "answered", "bytes": [1, 0]},
        "2520/1": {"outcome": "silent", "bytes": None},
        "3520/1": {"outcome": "silent", "bytes": None},
    }


@pytest.mark.parametrize("pv", ["EoAGAQ", "EoAGAQAA", "Eo*GAQA"])
def test_values_that_do_not_fit_the_list_are_refused(pv):
    assert _call("decodeProbeValues", _READS, pv) is None


def test_split_lines_are_joined():
    text = (
        "[I][vitohome:331]: Find the matching datapoint catalog: https://x/?id=20CB&hw=03&pl=20CB-abcdef "
        "(paste this line and the 2 below into the finder)\n"
        "[I][vitohome:331]: Setup values 2/2: GAQA\n"
        "[I][vitohome:331]: Setup values 1/2: EoA\n"
    )
    assert _call("parseSetupLines", text) == {"pl": "20CB-abcdef", "pv": "EoAGAQA"}


_SIDECAR = {
    "facts": {
        "S": {
            "probe": "7700/1",
            "offset": 0,
            "width": 1,
            "name": "Scheme",
            "options": {"1": "1: A1", "6": "6: A1 + M2 + WW"},
        },
        "B": {"probe": "7754/1", "offset": 0, "width": 1, "shift": 0, "mask": 1, "name": "Solar"},
        "G": {"probe": "gfa", "name": "Chip"},
    },
    "rules": {
        "m2": {"all": False, "tests": [["S", "==", 1], ["S", "==", 2]]},
        "sol": {"all": True, "tests": [["B", "==", 0]]},
        "chip": {"all": True, "tests": [["G", "!=", 33], ["G", "!=", 36]]},
    },
    "hides": [
        {"own": [], "menus": [["m2"]], "ids": ["HK2"]},
        {"own": ["sol"], "menus": [], "ids": ["SolarPump"]},
        {"own": ["chip"], "menus": [], "ids": ["NecOnly"]},
    ],
}


def _values(scheme=None, solar=None):
    out = {}
    if scheme is not None:
        out["7700/1"] = {"outcome": "answered", "bytes": [scheme]}
    if solar is not None:
        out["7754/1"] = {"outcome": "answered", "bytes": [solar]}
    return out


def test_rules_hide_with_reasons():
    out = _call("evaluateSetup", _SIDECAR, _values(scheme=1, solar=0), "20", {})
    assert out["hidden"] == {
        "HK2": ["Scheme is one of 1: A1, 2"],
        "SolarPump": ["Solar = 0"],
        "NecOnly": ["Chip is none of 33, 36"],
    }
    assert out["open"] == 0
    # The link's gfa= is the chip P80 names: 0x24 is 36, which the rule spares.
    nec = _call("evaluateSetup", _SIDECAR, _values(scheme=1, solar=0), "24", {})
    assert "NecOnly" not in nec["hidden"]


def test_unknown_facts_hide_nothing():
    out = _call("evaluateSetup", _SIDECAR, {}, None, {})
    assert out["hidden"] == {}
    assert out["open"] == 3


def test_an_implausible_value_counts_as_unknown():
    out = _call("evaluateSetup", _SIDECAR, _values(scheme=0x99), None, {})
    assert "HK2" not in out["hidden"]
    assert out["facts"]["S"]["plausible"] is False
    assert out["facts"]["S"]["source"] is None


def test_kw_fill_counts_only_where_0xff_is_an_option():
    sidecar = {
        "facts": {
            "N": {"probe": "7701/1", "offset": 0, "width": 1, "name": "No options"},
            "O": {"probe": "7702/1", "offset": 0, "width": 1, "name": "Has 255", "options": {"0": "0", "255": "255"}},
        },
        "rules": {},
        "hides": [],
    }
    fill = {"outcome": "answered", "bytes": [0xFF]}
    out = _call("evaluateSetup", sidecar, {"7701/1": fill, "7702/1": fill}, None, {})
    assert out["facts"]["N"]["value"] is None and out["facts"]["N"]["plausible"] is False
    assert out["facts"]["O"]["value"] == 255


def test_a_value_set_by_hand_wins():
    out = _call("evaluateSetup", _SIDECAR, _values(scheme=1), None, {"S": "6"})
    assert "HK2" not in out["hidden"]
    assert out["facts"]["S"]["source"] == "manual"
    forced = _call("evaluateSetup", _SIDECAR, _values(scheme=1), None, {"S": ""})
    assert forced["hidden"] == {}


def _base():
    with open(os.path.join(_REPO_ROOT, "example", "vitohome-base.yaml"), encoding="utf-8") as fh:
        return fh.read()


def test_the_setup_firmware_sets_the_choices_and_lists():
    yaml = _call(
        "setupFirmwareYaml",
        _base(),
        {
            "unit": "Vitodens 300",
            "deviceName": "heizung",
            "protocol": "KW",
            "board": "esp32s3",
            "ssidSecret": "my_ssid",
            "passwordSecret": "my_pw",
            "lists": [
                {"device": "20CB", "id": "20CB-abcdef", "reads": ["7700/1", "2520/1"]},
                {"device": None, "id": "any-1", "reads": ["7700/1"]},
            ],
        },
    )
    assert yaml.startswith("# Setup firmware from the vitohome catalog finder for: Vitodens 300.")
    for line in (
        "  device_name: heizung",
        '  viessmann_protocol: "KW" # P300, KW or GWG',
        "  esp32_variant: esp32s3",
        "  esp32_board: esp32-s3-devkitc-1",
        "  optolink_rx_pin: GPIO18",
        "  ssid: !secret my_ssid",
        "  password: !secret my_pw",
        "    - device: 0x20CB",
        "      list: 20CB-abcdef",
        '      reads: ["7700/1", "2520/1"]',
        "    - # any other device id",
    ):
        assert line in yaml.splitlines(), line


def test_esp8266_swaps_the_chip_block_and_gwg_reads_nothing():
    yaml = _call(
        "setupFirmwareYaml",
        _base(),
        {"protocol": "GWG", "board": "esp8266", "lists": [{"device": "2053", "id": "x", "reads": ["7700/1"]}]},
    )
    assert "\nesp8266:\n  board: d1_mini\n" in yaml
    assert "\nesp32:\n" not in yaml
    assert "  baud_rate: 0" in yaml
    assert "setup_probe" not in yaml


def test_the_setup_firmware_sends_the_link_to_home_assistant():
    for protocol in ("P300", "GWG"):
        yaml = _call("setupFirmwareYaml", _base(), {"protocol": protocol, "lists": []})
        lines = yaml.splitlines()
        link = lines.index("  on_finder_link:")
        assert lines.index("vitohome:") < link < lines.index("binary_sensor:"), protocol
        assert "        action: persistent_notification.create" in lines
        assert "          notification_id: ${device_name}-finder-link" in lines
        assert any('[Open the catalog finder](" + url + ")' in line for line in lines)
        # The text sensor gets the link first, before the wait for Home Assistant.
        assert lines[link + 1 : link + 3] == ["    - text_sensor.template.publish:", "        id: finder_link"]
        assert lines.index("    - text_sensor.template.publish:") < lines.index("    - wait_until:")
        assert "          if (url.size() <= 255)" in lines
        sensors = lines.index("text_sensor:")
        assert lines[sensors + 1 : sensors + 4] == [
            "  - platform: template",
            "    id: finder_link",
            '    name: "Finder link"',
        ]
        button = lines.index("button:")
        assert lines[button + 1 : button + 4] == [
            "  - platform: vitohome",
            "    type: finder_link",
            '    name: "Send finder link"',
        ]


def test_the_base_firmware_sends_no_notification():
    assert "on_finder_link" not in _base()
