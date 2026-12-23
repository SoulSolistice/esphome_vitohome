"""web/editor.js: what an edited cell may hold, what stays when the language
changes, and the first entities to tick.

    python -m pytest tests/unit/test_editor_edit.py -q
"""

import glob
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_EDITOR_JS = os.path.join(_REPO_ROOT, "web", "editor.js")
_CATALOGS = os.path.join(_REPO_ROOT, "example", "catalogs")
_NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(_NODE is None, reason="node is not installed")

_NUMBER = """number:
  - platform: vitohome
    name: "{name}"
    id: Setpoint
    address: 0x2306
    length: 1
    converter: {converter}
    min_value: {low}
    max_value: {high}
    step: {step}
    update_interval: 3600s
  - platform: vitohome
    # vito: overview
    name: "Other"
    id: Other
    address: 0x2307
    length: 1
    min_value: 0
    max_value: 10
    step: 1
"""


def _node(code, stdin=""):
    script = f"const e = require(process.argv[1]); const input = require('fs').readFileSync(0, 'utf8');\n{code}"
    done = subprocess.run([_NODE, "-e", script, _EDITOR_JS], input=stdin, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _errors(edits, **number):
    text = _NUMBER.format(**{"name": "Setpoint", "converter": "noconv", "low": 3, "high": 37, "step": 1, **number})
    return _node(
        """
const { text, edits } = JSON.parse(input);
const ent = e.parseCatalogYaml(text).entities[0];
process.stdout.write(JSON.stringify(edits.map(([key, value]) => e.cellError(ent, key, value))));
""",
        json.dumps({"text": text, "edits": edits}),
    )


@pytest.mark.parametrize("value", ["3600s", "30s", "5min", "1.5h", ".5s", "250ms", "2 minutes", "1d", "never", ""])
def test_an_interval_esphome_takes(value):
    assert _errors([["update_interval", value]]) == [""]


@pytest.mark.parametrize("value", ["banana", "5", "5 bananas", "-5s", "0s", "25d", "1h30min"])
def test_an_interval_esphome_refuses(value):
    assert _errors([["update_interval", value]]) != [""]


@pytest.mark.parametrize(
    ("key", "value", "good"),
    [
        ("min_value", "5", True),
        ("max_value", "30", True),
        ("min_value", "3", True),
        ("min_value", "2", False),  # below the catalog's range
        ("max_value", "38", False),
        ("max_value", "99999", False),
        ("min_value", "abc", False),
        ("min_value", "1e1", False),
        ("step", "0", False),
        ("step", "2", True),
        ("step", "0.5", False),  # whole degrees on the wire
        ("min_value", "4.5", False),
        ("name", "Anything / else", True),
    ],
)
def test_a_number_stays_in_the_catalogs_range(key, value, good):
    (error,) = _errors([[key, value]])
    assert (error == "") == good, error


def _name_errors(*names):
    """Each name, typed for the first entity."""
    text = _NUMBER.format(name="Setpoint", converter="noconv", low=3, high=37, step=1)
    return _node(
        """
const { text, names } = JSON.parse(input);
const { entities } = e.parseCatalogYaml(text);
process.stdout.write(JSON.stringify(names.map((name) => e.cellError(entities[0], "name", name, entities))));
""",
        json.dumps({"text": text, "names": names}),
    )


def test_the_firmwares_names_are_taken():
    sys.path.insert(0, os.path.join(_REPO_ROOT, "scripts"))
    from vitocatalog.constants import FIRMWARE_NAMES

    assert _node("process.stdout.write(JSON.stringify(e.FIRMWARE_NAMES));") == {
        k: sorted(v) for k, v in FIRMWARE_NAMES.items()
    }
    out = _node(
        """
const ent = (component) => ({ component, props: { name: "x", id: "x" }, originalProps: {}, modifiedProps: {} });
process.stdout.write(JSON.stringify(["sensor", "number"].map((c) => e.cellError(ent(c), "name", "Uptime", []))));
"""
    )
    assert out == ["The base firmware has a sensor of this name.", ""]


def test_a_name_esphome_refuses_is_not_taken():
    long_enough, too_long, umlauts, twin, own, cleared, substitution = _name_errors(
        "x" * 120, "x" * 121, "ü" * 61, "Other", "Setpoint", "", "Price $device_name"
    )
    assert substitution == "ESPHome reads $ as a substitution."
    assert (long_enough, own, cleared) == ("", "", "")
    assert too_long == "121 bytes long, and ESPHome takes 120."
    assert umlauts.startswith("122 bytes")
    assert twin == "Another number has this name (Other)."


def test_clearing_a_name_does_not_bring_back_one_taken_since():
    text = _NUMBER.format(name="Setpoint", converter="noconv", low=3, high=37, step=1)
    out = _node(
        """
const { entities } = e.parseCatalogYaml(input);
e.editCell(entities[0], "name", "Mine");
e.editCell(entities[1], "name", "Setpoint");
process.stdout.write(JSON.stringify(e.cellError(entities[0], "name", "", entities)));
""",
        text,
    )
    assert out == "Another number has this name (Other)."


def test_notes_say_what_matters_for_picking():
    out = _node(
        """
process.stdout.write(JSON.stringify(JSON.parse(input).map(e.shortNotes)));
""",
        json.dumps(
            [
                "signed: Vitosoft ParameterType Int, lower border 0",
                "confirmed: burner output at 0x55DC: 37 % [read on 0x20CB; address sweep 2026-11-30]\nsigned: a temperature",
                "CAUTION: Vitosoft marks this datapoint WRITABLE, but the export gives no\nusable range for it. To write it, declare it as a\n`number` with a min_value",
                "NOTE: the scale is not confirmed: the value may be tenths, so the real one ten times smaller\non 0x01 = 1: ON; off 0x00 = 0: OFF",
                "a line of its own\nand its second half.",
                "NOTE: Vitosoft hides this one when WPR_Anlagenschema == 1 or WPR_Anlagenschema == 3",
                "NOTE: Vitosoft has Div10 0..35 step 1 here, read like WPR_SepNCKreis_NatCooling_Neigung_Kuehlkennlinie",
                "NOTE: Vitosoft also defines this field as 'Flow rate 2' (WPR_AZB_2); Vitosoft hides this one when WPR_X == 1",
                "conversion 'MultOffset' -> noconv + filter (value = raw * 0.1953)",
                "NOTE: conversion 'LastBurnerCheck' has no preset; raw noconv emitted",
            ]
        ),
    )
    assert out == [
        "",
        "Read on a real unit.",
        "Read only: Vitosoft can write it, but gives no range.",
        'The scale is not confirmed: the real value may be ten times smaller.\nOn is "ON", off is "OFF".',
        "a line of its own and its second half.",
        "Vitosoft hides this one on some units.",
        "Scale or limits corrected: what Vitosoft gives here cannot be right.",
        "On some units this is 'Flow rate 2' instead.",
        "",
        "Not decoded: the raw number, Vitosoft's conversion for it is not known.",
    ]


def test_no_note_shows_the_generators_words():
    """Every note of every catalog, as the table shows it."""
    out = _node(
        """
const fs = require("fs"), path = require("path"), dir = input.trim(), odd = new Set();
for (const file of fs.readdirSync(dir).filter((f) => f.endsWith(".yaml")))
  for (const ent of e.parseCatalogYaml(fs.readFileSync(path.join(dir, file), "utf8")).entities)
    for (const note of e.shortNotes(ent.props._notes || "").split("\\n"))
      if (/0x|->|noconv|converter|\\w_\\w+_\\w/.test(note.replace(/["'].*["']/g, ""))) odd.add(note);
process.stdout.write(JSON.stringify([...odd]));
""",
        os.path.join(_CATALOGS, "en"),
    )
    assert out == []


def test_tenths_may_step_by_tenths():
    assert _errors([["step", "0.1"], ["min_value", "3.3"], ["step", "0.05"]], converter="div10") == [
        "",
        "",
        "A multiple of 0.1: the controller has no steps between.",
    ]


def test_the_range_is_the_catalogs_after_an_edit_too():
    text = _NUMBER.format(name="Setpoint", converter="noconv", low=3, high=37, step=1)
    out = _node(
        """
const ent = e.parseCatalogYaml(input).entities[0];
e.editCell(ent, "max_value", "20");
const back = [e.cellError(ent, "max_value", "37"), e.cellError(ent, "min_value", "21")];
e.editCell(ent, "max_value", "");
process.stdout.write(JSON.stringify([...back, ent.props.max_value, Object.keys(ent.modifiedProps)]));
""",
        text,
    )
    assert out == ["", "Not above the maximum, 20.", "37", []]


def test_the_catalogs_own_values_pass():
    """Narrowing a limit and putting the catalog's own back is always possible."""
    files = glob.glob(os.path.join(_CATALOGS, "en", "*.yaml"))
    assert len(files) > 100
    wrong = _node(
        """
const wrong = [];
for (const file of JSON.parse(input)) {
  for (const ent of e.parseCatalogYaml(require("fs").readFileSync(file, "utf8")).entities) {
    if (ent.component !== "number") continue;
    for (const key of ["min_value", "max_value", "update_interval"]) {
      // The text of another spelling, so the "own value" shortcut does not apply.
      const own = ent.props[key];
      if (own === undefined) continue;
      const spelled = key === "update_interval" ? own.replace("s", " s") : own.includes(".") ? own + "0" : own + ".0";
      const error = e.cellError(ent, key, spelled);
      if (error && !error.startsWith("A multiple of")) wrong.push([file, ent.props.id, key, own, error]);
    }
  }
}
process.stdout.write(JSON.stringify(wrong));
""",
        json.dumps(files),
    )
    assert wrong == []


def test_the_converter_scales_are_the_components():
    with open(os.path.join(_REPO_ROOT, "components", "vitohome", "__init__.py"), encoding="utf-8") as fh:
        source = fh.read()
    table = source[source.index("CONVERTERS = {") :]
    rows = re.findall(r'^    "(\w+)": Converter\(([^,]+), \w+, \([^)]*\), (\w+)', table, re.MULTILINE)
    encodable = {name: float(scale) for name, scale, writes in rows if writes == "True"}
    assert len(encodable) >= 9
    assert _node("process.stdout.write(JSON.stringify(e.CONVERTER_SCALE));") == encodable


def test_ticks_and_edits_follow_into_the_other_language():
    german = _NUMBER.format(name="Sollwert", converter="noconv", low=3, high=37, step=1)
    english = _NUMBER.format(name="Setpoint", converter="noconv", low=3, high=37, step=1)
    out = _node(
        """
const [german, english] = JSON.parse(input).map((t) => e.parseCatalogYaml(t));
german.entities[0].selected = true;
e.editCell(german.entities[0], "max_value", "20");
e.editCell(german.entities[1], "name", "Mine");
e.takeOver(german.entities, english.entities);
process.stdout.write(JSON.stringify(english.entities.map((x) => [x.selected, x.props.name, x.props.max_value, x.modifiedProps])));
""",
        json.dumps([german, english]),
    )
    assert out == [[True, "Setpoint", "20", {"max_value": "20"}], [False, "Mine", "10", {"name": "Mine"}]]


def test_the_starter_set_is_the_overview_else_what_is_measured():
    out = _node(
        """
const t = (name, tags = [], component = "sensor", device_class = "temperature") => ({ component, tags, props: { name, device_class } });
const ents = [t("Boiler temperature"), t("(01) Boiler temperature"), t("Set boiler temperature"), t("Kesselsolltemperatur"),
  t("Hours run", [], "sensor", "duration"), t("Burner flame", [], "binary_sensor", ""), t("Room setpoint", ["overview"], "number"),
  t("Pump", ["quickcheck"], "binary_sensor", "")];
const sets = [[...ents, t("Outside temperature", ["overview"])], ents, ents.slice(1)];
process.stdout.write(JSON.stringify(sets.map((set) => e.starterSet(set).map((x) => x.props.name))));
"""
    )
    # Never what writes, here the room setpoint, and nothing without a temperature.
    assert out == [["Outside temperature"], ["Boiler temperature", "Burner flame"], []]


def test_the_starter_set_of_every_catalog_only_reads():
    out = _node(
        """
const sizes = [];
for (const file of JSON.parse(input)) {
  const { entities } = e.parseCatalogYaml(require("fs").readFileSync(file, "utf8")), set = e.starterSet(entities);
  const overview = set.some((x) => x.tags.includes("overview"));
  sizes.push([set.length, set.filter((x) => e.WRITE_PLATFORMS.has(x.component)).length,
    overview || !set.length || set.some((x) => x.props.device_class === "temperature")]);
}
process.stdout.write(JSON.stringify(sizes));
""",
        json.dumps(glob.glob(os.path.join(_CATALOGS, "en", "*.yaml"))),
    )
    assert all(writing == 0 and measures for _size, writing, measures in out)
    assert sum(size > 0 for size, _writing, _measures in out) > 185


_REOPEN = """
const read = () => e.parseCatalogYaml(require("fs").readFileSync(input.trim(), "utf8"));
const { entities, anchors } = read(), meta = { file: "vscotho1_72.yaml", lang: "en", gfaChip: "24", setup: ["# Setup: 3 entities hidden for:", "#   A: 1 (probe)"] };
const pick = ["TiefpassTemperaturwert_ATS", "BedienRTSolltemperaturA1M1", "vitohome_dhw", "gfa_fehler_01", "VSKO_Scot_P1"];
for (const ent of entities) ent.selected = pick.includes(ent.props.id);
const room = entities.find((x) => x.props.id === pick[1]);
e.editCell(room, "name", "My room"); e.editCell(room, "max_value", "25");
const saved = e.buildExportYaml(entities, anchors, meta);
const reopen = (text) => { const to = read(), done = e.reopenSelection(text, to);
  const plain = (yaml) => yaml.replace(/# Taken along.*\\n/, ""); // what was taken along is ticked now
  return { ...done, again: plain(e.buildExportYaml(to.entities, to.anchors, meta)) === plain(text) }; };
// As a list of its own, all of it ticked.
const alone = (text) => { const own = e.parseCatalogYaml(text); for (const ent of own.entities) { ent.selected = true; }
  return e.missingLines(text, e.buildExportYaml(own.entities, own.anchors, meta)); };
"""


def _reopen(code):
    return _node(_REOPEN + code, os.path.join(_CATALOGS, "en", "vscotho1_72.yaml"))


def test_a_saved_selection_opens_in_its_catalog_and_comes_out_the_same():
    out = _reopen(
        """
process.stdout.write(JSON.stringify({ source: e.selectionSource(saved), head: { ...e.selectionHead(saved), edits: [...e.selectionHead(saved).edits] },
  done: reopen(saved), crlf: reopen(saved.replaceAll("\\n", "\\r\\n")).lost }));
"""
    )
    assert out["source"] == {"file": "vscotho1_72.yaml", "lang": "en"}
    assert out["head"] == {
        "edits": [["BedienRTSolltemperaturA1M1", ["name", "max_value"]]],
        "chip": "24",
        "setup": ["# Setup: 3 entities hidden for:", "#   A: 1 (probe)"],
    }
    assert (out["done"]["gone"], out["done"]["lost"], out["done"]["again"]) == ([], [], True)
    assert out["crlf"] == []


def test_a_file_changed_by_hand_does_not_open_in_the_catalog():
    """What the catalog cannot give back is named, and a list of its own keeps it."""
    out = _reopen(
        """
const files = {
  own: saved + '\\n  - platform: template\\n    name: "Mine"\\n    lambda: return 1;\\n',
  added: saved.replace("    id: TiefpassTemperaturwert_ATS\\n", "    id: TiefpassTemperaturwert_ATS\\n    on_value:\\n      - logger.log: hi\\n"),
  renamed: saved.replace("id: TiefpassTemperaturwert_ATS", "id: outside_temp"),
  value: saved.replace(/(id: TiefpassTemperaturwert_ATS[^]*?update_interval: )60s/, "$110s"),
  old: saved.replace('name: "Outside temperature"', 'name: "Outdoor"'),
};
process.stdout.write(JSON.stringify(Object.fromEntries(Object.entries(files).map(([k, text]) => [k, { ...reopen(text), changed: text !== saved, alone: alone(text) }]))));
"""
    )
    for what, got in out.items():
        assert got["changed"], what
        assert got["gone"] or got["lost"], what
        assert got["alone"] == [], what
    # An older catalog's name is not taken for the user's.
    assert out["old"]["lost"] == ['    name: "Outdoor"']


def test_the_page_shows_what_a_small_window_needs():
    """Layout the browser checks measured: the export steps wrap on a low window,
    and a phone row shows the note on a value that is not decoded."""
    with open(os.path.join(_REPO_ROOT, "web", "editor.html"), encoding="utf-8") as fh:
        css = fh.read()
    assert "#guide { flex-wrap: nowrap; }" in css and ".guide { flex-wrap: nowrap" not in css.replace("#guide", "")
    assert ':is(.writes, .undecoded) td[data-key="_notes"]' in css


def test_the_platforms_that_write_are_the_generators():
    sys.path.insert(0, os.path.join(_REPO_ROOT, "scripts"))
    from vitocatalog.exporter import _WRITE_PLATFORMS

    assert set(_node("process.stdout.write(JSON.stringify([...e.WRITE_PLATFORMS]));")) == _WRITE_PLATFORMS
