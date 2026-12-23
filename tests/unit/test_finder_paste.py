"""web/index.js, the finder: what a pasted line fills and clears, what the
unit search finds, and the protocol a setup firmware starts with.

The page's scripts run in Node with a stand-in for the document.

    python -m pytest tests/unit/test_finder_paste.py -q
"""

import json
import os
import shutil
import subprocess

import pytest

_WEB = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "web"))
_NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(_NODE is None, reason="node is not installed")

_DRIVER = r"""
const fs = require("fs"), path = require("path"), vm = require("vm");
const nodes = {};
const node = () => ({ value: "", dataset: {}, style: {}, classList: { add() {}, remove() {}, toggle() {} },
  addEventListener() {}, setAttribute() {}, append() {}, replaceChildren() {}, querySelectorAll: () => [] });
const context = vm.createContext({
  document: { getElementById: (id) => (nodes[id] ??= node()), createElement: node, createDocumentFragment: node,
    querySelectorAll: () => [] },
  location: { search: "", href: "" }, navigator: { language: "en" }, localStorage: { getItem: () => null },
  fetch: () => new Promise(() => {}), URLSearchParams, console,
});
const scripts = ["lookup.js", "setup.js", "index.js"].map((f) => fs.readFileSync(path.join(process.argv[1], f), "utf8"));
vm.runInContext(scripts.join("\n") + `
globalThis.page = {
  fields, setup, fromLine,
  ids: (query) => [...matchUnits(unitIndex(), query).keys()].sort(),
  protocol: (ids) => startProtocol(ids),
  load: (loaded) => { data = loaded; },
  // Where a link of the hub leads: a catalog file, or null for the finder.
  open: (search) => {
    location.search = search;
    clearUnit();
    fromQuery();
    const v = Object.fromEntries(Object.keys(fields).map((key) => [key, readField(key, fields[key].value)]));
    return { opens: linkedCatalog()?.catalog.file ?? null, asksPanel: panelOpen(v) };
  },
};`, context);
const { fields, setup, fromLine, ids, protocol, load, open } = context.page;
const call = JSON.parse(fs.readFileSync(0, "utf8"));
const paste = (line) => {
  // A field set by hand, not a line: {"gfa": "24"}.
  if (typeof line === "object") for (const [key, value] of Object.entries(line)) fields[key].value = value;
  else { nodes.line.value = line; fromLine(); }
  return { ...Object.fromEntries(Object.entries(fields).map(([k, f]) => [k, f.value])),
    pl: setup.pl, pv: setup.pv, message: nodes["line-error"]?.textContent || "" };
};
let out;
if (call.lines) out = call.lines.map(paste);
else {
  load(JSON.parse(fs.readFileSync(process.argv[2], "utf8")));
  out = call.queries ? call.queries.map(ids) : call.links ? call.links.map(open) : call.units.map(protocol);
}
process.stdout.write(JSON.stringify(out));
"""

_RESOLVE = os.path.join(_WEB, "..", "example", "catalogs", "resolve.json")

_FULL = "Device: 0x20CB (VScotHO1) HW=0x03 SW=0xC8 F0=0x0100 GFA=0x24"


def _run(**call):
    done = subprocess.run(
        [_NODE, "-e", _DRIVER, _WEB, _RESOLVE], input=json.dumps(call), capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _paste(*lines):
    """The fields after each of the lines, pasted one after another."""
    return _run(lines=lines)


def test_a_line_fills_the_fields():
    (after,) = _paste(_FULL)
    assert (after["id"], after["hw"], after["sw"], after["f0"], after["gfa"]) == ("20CB", "03", "C8", "0100", "24")


@pytest.mark.parametrize("ident", ["0x20CB (VScotHO1)", "0x2098 (V200KW2)"])
def test_the_next_unit_starts_from_nothing(ident):
    # The same device id too: another unit of the type has its own F0 and chip.
    _, after = _paste(_FULL, f"Device: {ident} HW=0x03 SW=0xC8")
    assert (after["f0"], after["gfa"], after["pl"], after["pv"]) == ("", "", "", "")
    assert after["id"] == ident[2:6]


def test_a_line_without_an_id_adds_to_what_is_there():
    _, after = _paste(_FULL, "HW=0x01")
    assert after["id"] == "20CB"


_LINK = "Device: 0x20CB HW=0x03 SW=0x51\nhttps://example.org/?id=20CB&hw=03&sw=51&pl=20CB-abc"


def test_value_lines_added_under_the_line_join_its_probe_list():
    values = "[I] Setup values 1/2: AbC\n[I] Setup values 2/2: dEf"
    first, joined, alone = _paste(_LINK, f"{_LINK}\n{values}", f"Device: 0x20CB (VScotHO1) HW=0x03 SW=0x51\n{values}")
    assert (first["pl"], first["pv"]) == ("20CB-abc", "")
    assert (joined["pl"], joined["pv"]) == ("20CB-abc", "AbCdEf")
    assert (alone["pl"], alone["pv"]) == ("20CB-abc", "AbCdEf")


def test_another_text_for_the_same_identification_is_another_unit():
    _, _, after = _paste(_LINK, {"gfa": "24"}, "Device: 0x20CB (VScotHO1) HW=0x03 SW=0x51")
    assert (after["pl"], after["gfa"]) == ("", "")


def test_adding_to_the_line_keeps_what_was_entered_by_hand():
    line = "Device: 0x20CB HW=0x03 SW=0x51"
    *_, after = _paste(line, {"gfa": "24"}, line + " ")
    assert after["gfa"] == "24"


def test_an_emptied_field_clears_the_unit_it_brought():
    _, after = _paste(_FULL, "")
    assert not any(after.values())
    # Fields filled by hand are not the paste field's to clear.
    _, by_hand = _paste({"id": "20CB"}, "")
    assert by_hand["id"] == "20CB"


@pytest.mark.parametrize("around", ["[Open the catalog finder](%s)", '"%s"', "<%s>", "Link: %s.", "%s"])
def test_a_link_is_read_without_what_stands_around_it(around):
    (unit,) = _paste(around % "https://example.org/?id=2098&hw=03&sw=10")
    assert (unit["id"], unit["hw"], unit["sw"], unit["message"]) == ("2098", "03", "10", "")


def test_a_link_opens_a_catalog_only_where_the_unit_is_known():
    links = ["?id=2053&sw=03", "?id=2053&sw=03&panel=0E0E03", "?id=2053&sw=03&panel=0F0F0F", "?id=20CB&hw=03&sw=C8&f0=0100"]
    unknown, bes, bem, vitotronic = _run(links=links)
    # The catalogs of a BEM and a BES write other EEPROM cells.
    assert unknown == {"opens": None, "asksPanel": True}
    assert (bes["opens"], bem["opens"]) == ("gwg_vbes_03.yaml", "gwg_vbem_03.yaml")
    assert vitotronic["opens"] and not vitotronic["asksPanel"]


@pytest.mark.parametrize("text", ["hello world", "Device ident 20CB hw 3 sw 81"])
def test_an_unreadable_text_does_not_leave_the_unit_before_it(text):
    _, after = _paste(_FULL, text)
    assert after.pop("message").startswith("No device id found")
    assert not any(after.values())


def test_a_text_without_an_id_says_so():
    (nothing,) = _paste("Device ident 20CB hw 3 sw 81")
    assert nothing["message"].startswith("No device id found")
    (values,) = _paste("Setup values 1/1: AbC")
    assert values["message"].startswith("No device id found")
    (good,) = _paste(_FULL)
    assert good["message"] == ""


@pytest.mark.parametrize(
    ("query", "found", "not_found"),
    [
        ("Vitodens 200-W", {"20C0", "20C2", "20C9", "20CB"}, {"204A"}),
        ("Vitodens 300-W", {"20C0", "20C2", "20CB"}, set()),
        ("vitodens 222-f", {"2053", "20CB"}, set()),  # "222 WS2", "2xx-W/F"
        ("Vitocal 200-S", {"204A"}, {"2046", "2047", "204C"}),
        ("Vitocal 300-G", {"2046"}, {"2047", "204C"}),
        ("KW2", {"2098"}, {"2094", "20CB"}),
        ("Vitodens 999", set(), {"20CB"}),
    ],
)
def test_a_unit_is_found_by_the_name_on_it(query, found, not_found):
    (ids,) = _run(queries=[query])
    assert found <= set(ids) and not not_found & set(ids)


def test_gwg_only_where_nothing_else_is_ticked():
    ids, alone = _run(queries=["Vitodens 300", "BT2"])
    assert "2053" in ids and len(ids) > 1
    # 2094 talks KW only, 20CB P300 and KW, 2049 P300 only.
    units = [ids, alone, ["2053", "2094"], ["2094", "20CB"], ["2049", "2094"], []]
    assert _run(units=units) == ["P300", "GWG", "KW", "KW", "P300", "P300"]
