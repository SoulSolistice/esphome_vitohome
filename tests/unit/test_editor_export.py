"""web/editor.js: what the editor exports is a config ESPHome takes.

The unit's selection and the companion with its fault texts go in the way the
page says, through `esphome config`.

    python -m pytest tests/unit/test_editor_export.py -q
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys

import pytest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_EDITOR_JS = os.path.join(_REPO_ROOT, "web", "editor.js")
_CATALOGS = os.path.join(_REPO_ROOT, "example", "catalogs", "en")
_NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(_NODE is None, reason="node is not installed")

# [{file, ids}] -> [{key, path, yaml}], the ids ticked in each catalog.
_DRIVER = r"""
const e = require(process.argv[1]), fs = require("fs"), path = require("path");
const out = JSON.parse(fs.readFileSync(0, "utf8")).map(({ file, ids }) => {
  const { entities, anchors } = e.parseCatalogYaml(fs.readFileSync(path.join(process.argv[2], file), "utf8"));
  if (ids === "starter") for (const ent of e.starterSet(entities)) ent.selected = true;
  else for (const ent of entities) ent.selected = ids.includes(ent.props.id.replace("!extend ", ""));
  return { ...e.exportPlace(file), yaml: e.buildExportYaml(entities, anchors, { file, lang: "en" }) };
});
process.stdout.write(JSON.stringify(out));
"""

_CONFIG = """esphome:
  name: export-check
esp32:
  board: esp32dev
  framework:
    type: esp-idf
external_components:
  - source:
      type: local
      path: {components}
    components: [vitohome]
logger:
uart:
  - id: uart_optolink
    rx_pin: GPIO16
    tx_pin: GPIO17
    baud_rate: 4800
    data_bits: 8
    parity: EVEN
    stop_bits: 2
vitohome:
  id: vito
  uart_id: uart_optolink
packages:
"""


def _export(*picks):
    done = subprocess.run(
        [_NODE, "-e", _DRIVER, _EDITOR_JS, _CATALOGS], input=json.dumps(picks), capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _config(tmp_path, exports):
    """`esphome config` on the exports, each saved and included as the page says."""
    lines = _CONFIG.format(components=os.path.join(_REPO_ROOT, "components"))
    for export in exports:
        target = tmp_path / "catalogs" / export["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(export["yaml"], encoding="utf-8")
        lines += f"  {export['key']}: !include catalogs/{export['path']}\n"
    device = tmp_path / "device.yaml"
    device.write_text(lines, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-m", "esphome", "config", str(device)], capture_output=True, text=True, check=False
    )


def test_a_companion_has_its_own_place_and_key():
    unit, companion = _export({"file": "vscotho1_72.yaml", "ids": []}, {"file": "gfa/chip_24.yaml", "ids": []})
    assert (unit["key"], unit["path"]) == ("catalog", "vscotho1_72_selected.yaml")
    assert (companion["key"], companion["path"]) == ("gfa", "gfa/chip_24.yaml")


def test_an_export_loaded_again_keeps_its_name():
    done = subprocess.run(
        [_NODE, "-e", "console.log(require(process.argv[1]).exportPlace('x_selected.yaml').path)", _EDITOR_JS],
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.strip() == "x_selected.yaml"


@pytest.mark.skipif(importlib.util.find_spec("esphome") is None, reason="ESPHome is not installed")
def test_a_selection_and_its_fault_texts_are_valid_together(tmp_path):
    faults = ["gfa_fehler_01", "gfa_fehler_02", "gfa_fehler_20"]
    unit, companion = _export({"file": "vscotho1_72.yaml", "ids": faults}, {"file": "gfa/chip_24.yaml", "ids": faults})
    done = _config(tmp_path, [unit, companion])
    assert done.returncode == 0, done.stdout[-1500:]
    assert "Flow limiter (FL)" in done.stdout
    # What the companion's text on the page and in the file warns of.
    fewer, _ = _export({"file": "vscotho1_72.yaml", "ids": faults[:1]}, {"file": "gfa/chip_24.yaml", "ids": []})
    done = _config(tmp_path, [fewer, companion])
    assert done.returncode != 0
    assert "gfa_fehler_02" in done.stdout + done.stderr
    assert all(f in companion["yaml"].split("text_sensor:")[0] for f in faults)


@pytest.mark.skipif(importlib.util.find_spec("esphome") is None, reason="ESPHome is not installed")
def test_the_starter_set_is_a_valid_config(tmp_path):
    done = _config(tmp_path, _export({"file": "vscotho1_72.yaml", "ids": "starter"}))
    assert done.returncode == 0, done.stdout[-1500:]
