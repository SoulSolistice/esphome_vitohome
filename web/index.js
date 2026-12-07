// UI logic for the vitohome catalog finder (web/index.html).
"use strict";

const REPO = "https://github.com/SoulSolistice/esphome_vitohome";
const RAW = "https://raw.githubusercontent.com/SoulSolistice/esphome_vitohome/main/example/catalogs/";
// Catalogs are committed per language under example/catalogs/<lang>/ (same
// file names in both); resolve.json is language-independent and sits above them.
const LANGS = ["de", "en"];
let lang = pickLanguage();
const catalogPath = (file) => "example/catalogs/" + lang + "/" + file;

const $ = (id) => document.getElementById(id);
const fields = { id: $("id"), hw: $("hw"), sw: $("sw"), f0: $("f0"), gfa: $("gfa"), panel: $("panel") };
// F0 and the panel are not hex bytes like the others: f0Value and gwgPanel
// (lookup.js) read them.
const limits = { id: 0xffff, hw: 0xff, sw: 0xff, gfa: 0xff };
const widths = { id: 4, hw: 2, sw: 2, gfa: 2 };
const readField = (key, text) => key === "f0" ? f0Value(text) : key === "panel" ? gwgPanel(text) : parseHex(text, limits[key]);
// Fields kept as typed: F0's digits and the panel's bytes or name.
const KEEP_TEXT = new Set(["f0", "panel"]);
let data = null;
let probes = null;
// pl= and pv= from the link or the pasted log: the setup firmware's values.
const setup = { pl: "", pv: "" };

function pickLanguage() {
  const asked = new URLSearchParams(location.search).get("lang");
  if (LANGS.includes(asked)) return asked;
  try {
    const kept = localStorage.getItem("vitohome-lang");
    if (LANGS.includes(kept)) return kept;
  } catch { /* storage unavailable: fall through */ }
  return (navigator.language || "").toLowerCase().startsWith("de") ? "de" : "en";
}

function editorUrl(file, token = "") {
  const params = new URLSearchParams({ lang, file });
  if (token) params.set("token", token);
  // The identification and the setup values: the editor shows them and hides
  // what the setup excludes.
  for (const key of ["id", "hw", "sw", "f0", "panel"]) if (fields[key].value.trim()) params.set(key, fields[key].value.trim().toUpperCase());
  if (setup.pl) params.set("pl", setup.pl);
  if (setup.pl && setup.pv) params.set("pv", setup.pv);
  const gfaVal = parseHex(fields.gfa.value, limits.gfa);
  if (gfaVal !== null) params.set("gfa", gfaVal.toString(16).toUpperCase().padStart(2, "0"));
  return "editor.html?" + params.toString();
}

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (key === "class") node.className = value; else node.setAttribute(key, value);
  }
  for (const child of children) node.append(child);
  return node;
}

const hexOf = (value, width) => "0x" + value.toString(16).toUpperCase().padStart(width, "0");
const badge = (kind, text) => el("span", { class: "badge " + kind }, text);
// Vitosoft's name for a type (resolve.json "product" / "short"), "" without one.
const productOf = (c) => (c.product && c.short ? c.product + " [" + c.short + "]" : c.product || c.short || "");
const note = (kind, ...children) => el("div", { class: "note " + kind }, ...children);

function openInEditorBtn(file, small = false, token = "") {
  return el("a", {
    class: small ? "btn btn-sm" : "btn btn-accent",
    href: editorUrl(file, token),
    target: "_blank",
    rel: "noopener"
  }, "Open in Editor");
}

function catalogCell(entry) {
  const c = entry.catalog;
  if (c.status === "ok") {
    const frag = document.createDocumentFragment();
    frag.append(
      el("a", { href: REPO + "/blob/main/" + catalogPath(c.file) }, c.file),
      openInEditorBtn(c.file, true, entry.token)
    );
    return frag;
  }
  if (c.status === "missing") return "not in the repository";
  if (c.status === "skipped") return "none: " + c.detail.replace(/^skipped:\s*/, "");
  return c.detail;
}

function tokenTable(entries, picked, withF0) {
  const head = el("tr", {}, el("th", {}, "Vitosoft token"));
  if (withF0) head.append(el("th", {}, "F0 range"));
  head.append(el("th", {}, "Catalog"));
  const table = el("table", {}, el("thead", {}, head));
  const body = el("tbody");
  for (const entry of entries) {
    const tokenCell = el("td", { class: "mono" }, entry.token);
    const product = productOf(entry.catalog);
    if (product) tokenCell.append(el("div", { class: "product" }, product));
    const row = el("tr", entry.token === picked ? { class: "picked" } : {}, tokenCell);
    if (withF0) {
      const f0 = entry.f0;
      // Decimal, as Vitosoft lists F0 (the _30 of VScotHO1_200_30).
      row.append(el("td", { class: "mono" }, !f0 ? "any" : f0[0] === f0[1] ? String(f0[0]) : f0[0] + "–" + f0[1]));
    }
    row.append(el("td", {}, catalogCell(entry)));
    body.append(row);
  }
  table.append(body);
  return table;
}

// The GFA companion for a catalog with a burner-control fault history:
// { chip, name, file } when the entered chip has texts, { chip: null } when no
// chip is entered, { chip, unknown: true } when the chip has none.
function gfaChoice(c, gfa) {
  if (!c.gfa) return null;
  if (gfa === null || gfa === undefined) return { chip: null };
  const chip = gfa.toString(16).toUpperCase().padStart(2, "0");
  const chips = (data && data.gfa_chips) || {};
  if (!Object.prototype.hasOwnProperty.call(chips, chip)) return { chip, unknown: true };
  return { chip, name: chips[chip], file: "gfa/chip_" + chip + ".yaml" };
}

function gfaNote(choice) {
  const chips = (data && data.gfa_chips) || {};
  const known = Object.keys(chips).sort().map((k) => k + (chips[k] ? " " + chips[k] : "")).join(", ");
  if (choice.chip === null) {
    return note("", el("p", {},
      "This unit has a burner-control (GFA) fault history. Its texts depend on the burner-control chip, not on the device type. The hub logs it at boot as ",
      el("code", {}, "GFA=0x…"), " in the identification line and adds it to the finder link; paste that line, or enter the chip, to add the matching companion. Known chips: ", known, "."));
  }
  if (choice.unknown) {
    return note("warn-note", el("p", {}, "Vitosoft has no fault texts for GFA chip ", el("code", {}, choice.chip),
      "; the GFA history shows raw codes. Known chips: ", known, "."));
  }
  return note("", el("p", {}, "GFA chip ", el("code", {}, choice.chip), choice.name ? " (" + choice.name + ")" : "",
    ": the companion ", el("a", { href: REPO + "/blob/main/" + catalogPath(choice.file) }, el("code", {}, catalogPath(choice.file))),
    " ", openInEditorBtn(choice.file, true),
    " adds its fault texts to the catalog's GFA history. Save it in ", el("code", {}, "catalogs/gfa/"), ". ",
    "The catalog's burner-control datapoints (", el("code", {}, "access: gfa"), ") carry the chips Vitosoft lists them for; ",
    "the editor opened from here shows only this chip's."));
}

// The device listing (resolve.json "devices"): the protocols a device id talks.
// An id it does not list: GWG for the two GWG ids, else P300, then KW.
const GWG_IDS = ["2053", "2054"];
const BASE_FIRMWARE = REPO + "/blob/main/example/vitohome-base.yaml";
const idKey = (id) => id.toString(16).toUpperCase().padStart(4, "0");

function protocolsOf(key) {
  const d = data && data.devices && data.devices[key];
  if (d) return d;
  return { protocols: GWG_IDS.includes(key) ? ["GWG"] : ["P300", "KW"], guess: true };
}

function protocolNote(key) {
  const d = protocolsOf(key);
  const confirmed = d.confirmed || [];
  const first = d.protocols[0];
  const parts = [el("strong", {}, "Protocol: "), d.protocols.map((p) => p + (confirmed.includes(p) ? " (confirmed)" : "")).join(", then ")];
  const guessed = d.guess || d.source === "guess";
  if (d.guess) {
    parts.push(". The device listing does not know this id; this is the usual order, not a fact about the unit.");
  } else if (d.source === "guess") {
    parts.push(". A guess from the controller's generation: no unit or table backs it yet." + (d.note ? " " + d.note : ""));
  } else {
    parts.push(". Source: " + d.source + (d.reports ? "; confirmed by " + d.reports.join(", ") : "") + ".");
    if (d.note) parts.push(" " + d.note);
  }
  const p = el("p", {}, ...parts);
  const next = d.protocols.length > 1
    ? el("p", {}, "Set ", el("code", {}, "viessmann_protocol: \"" + first + "\""), " in the ",
      el("a", { href: BASE_FIRMWARE }, "base firmware"), ". If the log shows no link after the start-up window (90 s), try ",
      d.protocols.slice(1).join(", then "), ", and report what linked.")
    : el("p", {}, "Set ", el("code", {}, "viessmann_protocol: \"" + first + "\""), " in the ",
      el("a", { href: BASE_FIRMWARE }, "base firmware"), ".");
  return note(guessed ? "warn-note" : "", p, next);
}

// The device listing as the finder's list: one group per product family
// (Vitodens, Vitocal, Vitotronic, ...), one entry per device id, labelled
// with its products and the protocol it starts with.
function deviceGroups() {
  const groups = new Map();
  for (const [id, d] of Object.entries((data && data.devices) || {})) {
    const products = d.products || [];
    const family = (products[0] || "").match(/^Vito[a-z]+/i);
    const group = family ? family[0] : "Other";
    const first = d.protocols[0];
    const mark = (d.confirmed || []).includes(first) ? " (confirmed)" : d.source === "guess" ? " (guess)" : "";
    const unit = products.join(" / ") || d.controller || "0x" + id;
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group).push({ id, unit, label: unit + " · 0x" + id + " → " + first + mark });
  }
  for (const entries of groups.values()) entries.sort((a, b) => a.label.localeCompare(b.label));
  return [...groups.entries()].sort(([a], [b]) => (a === "Other") - (b === "Other") || a.localeCompare(b));
}

// Every token a resolve.json ident entry leads to.
function tokensOf(entry, out = new Set()) {
  if (Array.isArray(entry)) {
    for (const v of entry) if (typeof v === "string") out.add(v); else tokensOf(v, out);
  } else if (entry && typeof entry === "object") {
    for (const [k, v] of Object.entries(entry)) {
      if (k === "token" && typeof v === "string") out.add(v); else tokensOf(v, out);
    }
  }
  return out;
}

// A listed id's names: its products, then Vitosoft's names of its catalogs.
function vitosoftNames(id) {
  const own = (data.devices[id] && data.devices[id].products) || [];
  const names = new Set(own);
  for (const token of tokensOf(data.idents[id] || {})) {
    const t = data.tokens[token];
    if (t && t.product) names.add(t.product);
  }
  return [...names];
}

// What a unit can be looked up by: Vitosoft's product names per catalog and
// the device listing's controller types and products, each with its ids.
function unitIndex() {
  const ids = {};
  for (const [id, entry] of Object.entries(data.idents || {})) {
    for (const token of tokensOf(entry)) (ids[token] = ids[token] || new Set()).add(id);
  }
  const rows = [];
  for (const [token, t] of Object.entries(data.tokens || {})) {
    if (!ids[token] || t.status !== "ok") continue;
    const text = [t.product, t.short, token].filter(Boolean).join(" · ");
    rows.push({ text, ids: ids[token] });
  }
  for (const [id, d] of Object.entries(data.devices || {})) {
    rows.push({ text: [d.controller, ...(d.products || [])].filter(Boolean).join(" · "), ids: new Set([id]) });
  }
  return rows;
}

function matchUnits(rows, query) {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const found = new Map();
  if (!words.length) return found;
  for (const row of rows) {
    const text = row.text.toLowerCase();
    if (!words.every((w) => text.includes(w))) continue;
    for (const id of row.ids) {
      if (!found.has(id)) found.set(id, []);
      if (found.get(id).length < 3 && !found.get(id).includes(row.text)) found.get(id).push(row.text);
    }
  }
  return found;
}

async function fetchFirst(urls, asJson) {
  for (const url of urls) {
    try {
      const response = await fetch(url);
      if (response.ok) return asJson ? await response.json() : await response.text();
    } catch { /* try the next source */ }
  }
  return null;
}

const BASE_SOURCES = ["vitohome-base.yaml", "../example/vitohome-base.yaml",
  "https://raw.githubusercontent.com/SoulSolistice/esphome_vitohome/main/example/vitohome-base.yaml"];

// Without an identification: the setup firmware, from the unit, the board
// and the Wi-Fi secrets. It is the base firmware with the protocol set and
// the probe lists of the unit's device ids.
function startPanel() {
  const rows = unitIndex();
  const listed = new Map();
  const pick = el("select", { id: "unit-pick" }, el("option", { value: "" }, "Pick your unit, or search below"));
  for (const [group, entries] of deviceGroups()) {
    const options = el("optgroup", { label: group });
    for (const entry of entries) {
      options.append(el("option", { value: entry.id }, entry.label));
      listed.set(entry.id, entry);
    }
    pick.append(options);
  }
  const query = el("input", { id: "unit", type: "search", placeholder: "Vitodens 300, HO1, Vitocal 222-S, …", autocomplete: "off" });
  const unknown = el("input", { id: "unit-unknown", type: "checkbox" });
  const matches = el("div");
  const protocol = el("select", { id: "protocol" });
  for (const p of ["P300", "KW", "GWG"]) protocol.append(el("option", { value: p }, p));
  const protocolHelp = el("div");
  const board = el("select", { id: "board" });
  for (const [key, b] of Object.entries(SETUP_BOARDS)) board.append(el("option", { value: key }, b.label));
  const rx = el("input", { id: "rx", value: SETUP_BOARDS.esp32c3.rx });
  const tx = el("input", { id: "tx", value: SETUP_BOARDS.esp32c3.tx });
  const name = el("input", { id: "devname", value: "viessmann-optolink" });
  const ssid = el("input", { id: "ssid-secret", value: "wifi_ssid" });
  const password = el("input", { id: "password-secret", value: "wifi_password" });
  const write = el("button", { type: "button", class: "btn btn-accent" }, "Write the setup firmware");
  const output = el("div");
  let picked = [];

  const pickedIds = () => picked.filter((p) => p.box.checked).map((p) => p.id);

  function updateProtocol() {
    const ids = pickedIds();
    protocolHelp.replaceChildren();
    if (!ids.length) {
      protocolHelp.append(note("warn-note", el("p", {},
        "Without a unit the setup firmware starts with P300, which most Vitotronic units from the HC1/HC2/HO1 generation on talk; if the log shows no link after 90 s, try KW. Gas wall units with a VR20 control and a BEM, BES or BT2 panel talk GWG.")));
      protocol.value = "P300";
      return;
    }
    const firsts = new Set(ids.map((id) => protocolsOf(id).protocols[0]));
    protocol.value = [...firsts][0];
    if (firsts.size > 1) {
      protocolHelp.append(note("warn-note", el("p", {}, "These device ids start with different protocols (",
        [...firsts].join(", "), "). Narrow the unit down, or flash and change the protocol if there is no link.")));
    }
    for (const id of ids.slice(0, 3)) protocolHelp.append(protocolNote(id));
  }

  function updateMatches() {
    matches.replaceChildren();
    picked = [];
    if (unknown.checked) {
      updateProtocol();
      return;
    }
    const found = pick.value ? new Map([[pick.value, vitosoftNames(pick.value)]]) : matchUnits(rows, query.value);
    if (!pick.value && !query.value.trim()) {
      updateProtocol();
      return;
    }
    if (!found.size) {
      matches.append(el("p", { class: "hint" }, "No product or controller type matches. Try fewer words, the type plate's controller type, or tick \"I don't know\"."));
      updateProtocol();
      return;
    }
    const list = el("div", { class: "unit-list" });
    for (const [id, texts] of [...found.entries()].sort((a, b) => a[0].localeCompare(b[0])).slice(0, 24)) {
      const box = el("input", { type: "checkbox", id: "id-" + id });
      box.checked = true;
      box.addEventListener("change", updateProtocol);
      const probeList = probeListFor(id);
      list.append(el("label", { class: "unit-row", for: "id-" + id }, box, " ",
        el("code", {}, "0x" + id), " ", texts.join(" | "),
        probeList ? el("span", { class: "product" }, " · " + probeList.reads.length + " setup reads") : ""));
      picked.push({ id, box });
    }
    if (found.size > 24) list.append(el("p", { class: "hint" }, found.size - 24 + " more device ids match; narrow the search."));
    matches.append(el("p", { class: "hint" }, "Device ids that match (the unit has one; the firmware carries a probe list for each ticked one and picks its own after the identification):"), list);
    updateProtocol();
  }

  board.addEventListener("change", () => {
    rx.value = SETUP_BOARDS[board.value].rx;
    tx.value = SETUP_BOARDS[board.value].tx;
  });
  pick.addEventListener("change", () => {
    if (pick.value) query.value = "";
    updateMatches();
  });
  query.addEventListener("input", () => {
    if (query.value.trim()) pick.value = "";
    updateMatches();
  });
  unknown.addEventListener("change", () => {
    query.disabled = unknown.checked;
    pick.disabled = unknown.checked;
    updateMatches();
  });

  write.addEventListener("click", async () => {
    output.replaceChildren(el("p", {}, "Loading the base firmware…"));
    const base = await fetchFirst(BASE_SOURCES, false);
    if (!base) {
      output.replaceChildren(note("stop-note", el("p", {}, "The base firmware could not be loaded.")));
      return;
    }
    const ids = unknown.checked ? [] : pickedIds();
    const lists = [];
    for (const id of ids) {
      const list = probeListFor(id);
      if (list) lists.push({ device: id, id: list.id, reads: list.reads });
    }
    const fallback = probeListFor("any");
    if (fallback) lists.push({ device: null, id: fallback.id, reads: fallback.reads });
    const named = pick.value ? listed.get(pick.value).unit : query.value.trim();
    const unit = unknown.checked ? "unknown unit" : (named + (ids.length ? " (0x" + ids.join(", 0x") + ")" : ""));
    const yaml = setupFirmwareYaml(base, {
      unit, deviceName: name.value.trim(), protocol: protocol.value, board: board.value,
      rx: rx.value.trim(), tx: tx.value.trim(), ssidSecret: ssid.value.trim(), passwordSecret: password.value.trim(), lists,
    });
    const text = el("textarea", { class: "yaml-out", spellcheck: "false", readonly: "" });
    text.value = yaml;
    const copy = el("button", { type: "button" }, "Copy");
    copy.addEventListener("click", () => {
      navigator.clipboard.writeText(yaml).then(() => { copy.textContent = "Copied"; }, () => { copy.textContent = "Copy failed"; });
    });
    const file = (name.value.trim() || "viessmann-optolink") + ".yaml";
    const download = el("a", { class: "btn", download: file, href: URL.createObjectURL(new Blob([yaml], { type: "text/yaml" })) }, "Download " + file);
    output.replaceChildren(
      el("div", { class: "catalog-line" }, copy, download),
      text,
      note("warn-note",
        el("p", {}, el("strong", {}, "Check before you flash:")),
        el("ul", {},
          el("li", {}, "ESPHome 2026.11.0 or newer (the file says min_version)."),
          el("li", {}, "Your secrets.yaml has ", el("code", {}, ssid.value.trim() || "wifi_ssid"), ", ",
            el("code", {}, password.value.trim() || "wifi_password"), ", ", el("code", {}, "wifi_ap_password"), " and ",
            el("code", {}, "esphome-api"), "."),
          el("li", {}, "The pins match your wiring (RX ", el("code", {}, rx.value.trim()), ", TX ", el("code", {}, tx.value.trim()),
            "); ESPHome warns about strapping pins. The board's PlatformIO name is a generic one: change esp32_board if yours differs."),
          el("li", {}, "For the link as a notification in Home Assistant: after adopting the device, open its ESPHome integration entry, ",
            el("em", {}, "Configure"), ", and tick ", el("em", {}, "Allow the device to perform Home Assistant actions"),
            ", then press its ", el("em", {}, "Send finder link"), " button. Its ", el("em", {}, "Finder link"),
            " sensor shows the link to copy either way; the log has it too."),
          el("li", {}, protocol.value === "GWG"
            ? "GWG units have no display rules, so this firmware reads no setup values; the link picks the catalog, on 0x2053 by the operating unit (BES or BEM) as well."
            : lists.length
              ? "After the identification the hub reads " + lists.map((l) => l.reads.length).join(" / ") +
                " setup values and logs the finder link with them; open it, and the editor shows the datapoints of this setup."
              : "No probe list is known for these ids; the link picks the catalog."))));
  });

  updateProtocol();
  return el("div", { class: "panel" },
    el("h2", {}, "No identification yet? Write the setup firmware"),
    el("p", {}, "The setup firmware is the ", el("a", { href: BASE_FIRMWARE }, "base firmware"),
      " for your board and network, with the protocol set and, for P300 and KW, the reads that tell the editor which heating circuits, solar or extensions your unit has. It logs the identification and a link back here."),
    el("label", { for: "unit-pick" }, "1. Your unit: pick it from the list, or search for the product name from the boiler or the controller type from its type plate"),
    pick, query, el("label", { class: "inline" }, unknown, " I don't know"), matches,
    el("label", { for: "protocol" }, "Protocol"), protocol, protocolHelp,
    el("label", { for: "board" }, "2. ESP board"), board,
    el("div", { class: "fields two" },
      el("div", {}, el("label", { for: "rx" }, "Optolink RX pin"), rx),
      el("div", {}, el("label", { for: "tx" }, "Optolink TX pin"), tx)),
    el("label", { for: "devname" }, "3. Device name"), name,
    el("div", { class: "fields two" },
      el("div", {}, el("label", { for: "ssid-secret" }, "Wi-Fi SSID: !secret"), ssid),
      el("div", {}, el("label", { for: "password-secret" }, "Wi-Fi password: !secret"), password)),
    el("p", {}, write), output);
}

// probes.json: the current probe list of a device id ("any": the default).
function probeListFor(key) {
  const id = probes && probes.current && probes.current[key];
  return id ? { id, reads: probes.lists[id].reads } : null;
}

// What the setup firmware sent, for the match panel.
function setupNote(r) {
  if (!setup.pl) return "";
  const list = probes && probes.lists && probes.lists[setup.pl];
  if (!list) return note("warn-note", el("p", {}, "Setup values for probe list ", el("code", {}, setup.pl), ", which this page does not know (yet)."));
  if (!setup.pv) return note("warn-note", el("p", {}, "The setup values are missing: paste the link line and the numbered ", el("code", {}, "Setup values n/m:"), " lines the hub logged."));
  const values = decodeProbeValues(list.reads, setup.pv);
  if (!values) return note("stop-note", el("p", {}, "The setup values do not fit probe list ", el("code", {}, setup.pl), "."));
  const answered = Object.values(values).filter((v) => v.outcome === "answered").length;
  return note("", el("p", {}, "Setup values: ", answered + " of " + list.reads.length + " reads answered (list ", el("code", {}, setup.pl),
    "). The editor opened from here hides what this setup excludes", r.catalog && r.catalog.setup ? "." : "; this catalog has no display rules, so it hides nothing."));
}

function catalogBlock(entry) {
  const c = entry.catalog;
  const out = document.createDocumentFragment();
  if (c.status === "ok") {
    const gfa = gfaChoice(c, parseHex(fields.gfa.value, limits.gfa));
    let snippet = "packages:\n  heater: !include catalogs/" + c.file + "\n";
    if (gfa && gfa.file) snippet += "  gfa: !include catalogs/" + gfa.file + "\n";
    const copy = el("button", { type: "button" }, "Copy");
    copy.addEventListener("click", () => {
      navigator.clipboard.writeText(snippet).then(() => { copy.textContent = "Copied"; }, () => { copy.textContent = "Copy failed"; });
    });
    out.append(
      el("div", { class: "catalog-line" },
        el("span", {}, "Catalog file: ",
          el("a", { href: REPO + "/blob/main/" + catalogPath(c.file) }, el("code", {}, catalogPath(c.file))),
          " (", el("a", { href: RAW + lang + "/" + c.file, download: c.file }, "raw"), ")"
        ),
        openInEditorBtn(c.file, false, entry.token)
      ),
      el("p", {}, "Save it next to your device YAML in a ", el("code", {}, "catalogs/"), " folder and include it as a package:"),
      el("pre", {}, snippet), copy,
      ...(gfa ? [gfaNote(gfa)] : []),
      note("warn-note", el("p", {}, "A full catalog registers every datapoint, including the ones left disabled in Home Assistant. On a small ESP, copy only the entities you need into your own file. Not every address answers on every firmware: verify values on your unit.")),
    );
  } else if (c.status === "missing") {
    out.append(note("stop-note",
      el("p", {}, el("strong", {}, "This catalog is not in the repository.")),
      el("p", {}, "The unit is known, but its catalog file is not committed. Generate it from the Vitosoft export with ",
        el("code", {}, "scripts/gen_catalog.py --export-all"), " (see scripts/README.md).")));
  } else if (c.status === "skipped" && /no Optolink-reachable/.test(c.detail)) {
    out.append(note("stop-note",
      el("p", {}, el("strong", {}, "There is no catalog for this unit.")),
      el("p", {}, "Every datapoint the Vitosoft export lists for it needs an access method the Optolink interface cannot drive.")));
  } else if (c.status === "skipped") {
    out.append(note("stop-note",
      el("p", {}, el("strong", {}, "There is no catalog for this unit"), " (", c.detail, ").")));
  } else {
    out.append(note("stop-note", el("p", {}, "No catalog was generated for this token (", c.detail, ").")));
  }
  return out;
}

function render() {
  const out = $("result");
  out.replaceChildren();
  if (!data) return;
  const v = {};
  for (const key of Object.keys(fields)) v[key] = readField(key, fields[key].value);
  for (const key of Object.keys(fields)) {
    fields[key].setAttribute("aria-invalid", fields[key].value.trim() !== "" && v[key] === null ? "true" : "false");
  }
  if (v.id === null) {
    if (Object.values(fields).every((f) => f.value.trim() === "")) out.append(startPanel());
    return;
  }

  const r = lookup(data, v.id, panelHw(v.id, v.hw, v.panel), v.sw, v.f0);
  const panel = el("div", { class: "panel" });
  out.append(panel);
  const idText = hexOf(v.id, 4);

  if (r.kind === "unknown") {
    panel.append(el("h2", {}, "Unknown device id"),
      el("p", {}, "The Vitosoft export has no device type with identification ", el("code", {}, idText), ". Check the value, or use the raw scanner example to explore the unit."));
    return;
  }
  const protocol = protocolNote(idKey(v.id));
  if (r.kind === "family") {
    if (r.tokens.length === 1) {
      panel.append(el("h2", {}, "Match"), el("div", {}, badge("ok", "Only device type with this id")),
        el("div", { class: "token" }, r.tokens[0].token), protocol, catalogBlock(r.tokens[0]));
      return;
    }
    panel.append(el("h2", {}, "Cannot be narrowed down"), protocol,
      el("p", {}, r.tokens.length + " device types share identification ", el("code", {}, idText),
        ". They are told apart by a longer identification key, not by the hardware and software index the hub reads."),
      tokenTable(r.tokens, null, false));
    return;
  }
  if (r.kind === "need-sw") {
    panel.append(el("h2", {}, "Software index needed"), protocol,
      el("p", {}, "Identification ", el("code", {}, idText), " covers several device types. Enter the SW index to pick one."),
      tokenTable(r.tokens, null, false));
    return;
  }

  panel.append(el("h2", {}, "Match"));
  const badges = el("div");
  const swRange = r.sw[0] === r.sw[1] ? hexOf(r.sw[0], 2) : hexOf(r.sw[0], 2) + "–" + hexOf(r.sw[1], 2);
  if (r.how === "range") badges.append(badge("ok", "SW index inside catalogued range"));
  if (r.how === "floor") badges.append(badge("warn", "SW index not listed: nearest lower revision"));
  if (r.how === "lowest") badges.append(badge("warn", "SW index below all listed: lowest revision"));
  if (r.hwIgnored) badges.append(badge("warn", "HW index not listed: ignored"));
  if (r.f0 === "missing" || r.f0 === "no-match") badges.append(badge("warn", "F0 decides: generic variant shown"));
  if (r.f0 === "matched") badges.append(badge("ok", "F0 matched"));
  panel.append(badges, el("div", { class: "token" }, r.token));
  if (productOf(r.catalog)) panel.append(el("div", { class: "product" }, "Vitosoft: " + productOf(r.catalog)));
  panel.append(protocol);
  const unit = panelNote(v);
  if (unit) panel.append(unit);

  if (r.how !== "range") {
    panel.append(note("warn-note", el("p", {},
      "Software index ", el("code", {}, hexOf(v.sw, 2)), " (" + v.sw + " decimal) is not listed for this device in the Vitosoft export. ",
      r.how === "floor"
        ? "The nearest lower listed revision is shown, on the assumption that a revision applies from its software index onwards."
        : "It is below every listed revision, so the lowest one is shown.",
      " Treat this as a starting point and verify values on the unit.")));
  }
  if (r.hwIgnored) {
    panel.append(note("warn-note", el("p", {},
      "Hardware index ", el("code", {}, hexOf(v.hw, 2)), " does not occur for this device in the export (listed: ",
      r.hwCatalogued.map((h) => "0x" + h).join(", "), "). The match uses the software index only.")));
  }
  if (r.f0 !== null) {
    panel.append(note(r.f0 === "matched" ? "" : "warn-note",
      el("p", {}, "For software index " + swRange + " this device has several variants, told apart by F0 (Vitosoft: Erweiterte Gerätekennung): the two bytes at ",
        el("code", {}, "0x00F0"), " read as one little-endian number, compared in decimal. The hub logs the raw bytes, e.g. ",
        el("code", {}, "F0=0x1E00"), " for F0 30, the ", el("code", {}, "_30"), " of ", el("code", {}, "VScotHO1_200_30"), ". ",
        r.f0 === "matched"
          ? "F0 " + r.f0Value + " selects the highlighted variant."
          : r.f0 === "no-match" ? "F0 " + r.f0Value + " matches none of the listed ranges; the generic variant is highlighted."
          : "Without it, the generic variant is highlighted."),
      tokenTable([...r.candidates].sort((a, b) => (a.f0 ? a.f0[0] : -1) - (b.f0 ? b.f0[0] : -1)), r.token, true)));
  }
  panel.append(setupNote(r), catalogBlock(r));
  if (r.unranged.length && r.how !== "range") {
    panel.append(note("", el("p", {}, "Same device id, but listed without a hardware/software range, so never selected automatically:"),
      tokenTable(r.unranged, null, false)));
  }
}

// What the operating unit did to the lookup (GWG 0x2053 only).
function panelNote(v) {
  if (v.id !== 0x2053 || v.panel === null) return null;
  if (v.panel === "none") {
    return note("warn-note", el("p", {}, "The panel bytes ", el("code", {}, fields.panel.value.trim().toUpperCase()),
      " name no operating unit (with a BES they read 0E 0E 03, with a BEM 0F 0F 0F; without a panel the first two count down). The hardware index decides."));
  }
  const family = v.panel === "BES" ? "VBES" : "VBEM";
  if (panelHw(v.id, v.hw, v.panel) !== (v.panel === "BES" ? 0x02 : 0x01)) {
    return note("warn-note", el("p", {}, "Operating unit " + v.panel + ", but hardware index " + hexOf(v.hw, 2) +
      " is neither VBEM (0x01) nor VBES (0x02), so it decides."));
  }
  const read = v.hw === null ? "" : " The unit reports hardware index " + hexOf(v.hw, 2) + "; the VR20 reports 0x01 with either panel.";
  return note("", el("p", {}, "Operating unit " + v.panel + ", from the VR20's memory: the " + family + " catalogs." + read +
    " Seen on three units so far; if the catalog does not fit your panel, please report it."));
}

function fromLine() {
  const pasted = $("line").value;
  let parsed = parseIdentification(pasted);
  // The link itself, as the hub logs it: its query has the same fields.
  const link = /[?&]id=([0-9a-f]{4})[^\s]*/i.exec(pasted);
  if (parsed.id === null && link) {
    const params = new URLSearchParams(link[0].slice(link[0].indexOf("?") >= 0 ? link[0].indexOf("?") : 0).replace(/^[?&]/, ""));
    parsed = { id: parseHex(params.get("id"), 0xffff), hw: parseHex(params.get("hw"), 0xff), sw: parseHex(params.get("sw"), 0xff),
      f0: params.get("f0"), gfa: parseHex(params.get("gfa"), 0xff), panel: params.get("panel") };
  }
  const values = parseSetupLines(pasted);
  if (values.pl) {
    setup.pl = values.pl;
    setup.pv = values.pv || "";
  }
  for (const key of Object.keys(fields)) {
    if (parsed[key] === null || parsed[key] === undefined) continue;
    fields[key].value = KEEP_TEXT.has(key) ? parsed[key] : parsed[key].toString(16).toUpperCase().padStart(widths[key], "0");
  }
  render();
}

function fromQuery() {
  const params = new URLSearchParams(location.search);
  setup.pl = params.get("pl") || "";
  setup.pv = params.get("pv") || "";
  for (const key of Object.keys(fields)) {
    const value = readField(key, params.get(key));
    if (value === null) continue;
    // F0 keeps its digits: four are the hub's two raw bytes (f0Value).
    fields[key].value = KEEP_TEXT.has(key) ? params.get(key).trim().replace(/^0x/i, "").toUpperCase()
      : value.toString(16).toUpperCase().padStart(widths[key], "0");
  }
  if (fields.id.value) $("line").value = linkLine();
}

// The fields a link filled, as the hub's log line, so the paste field shows
// this unit instead of the placeholder's example.
function linkLine() {
  const f = (key) => fields[key].value;
  const parts = ["Device: 0x" + f("id")];
  if (f("hw")) parts.push("HW=0x" + f("hw"));
  if (f("sw")) parts.push("SW=0x" + f("sw"));
  if (f("gfa")) parts.push("GFA=0x" + f("gfa"));
  if (f("f0")) parts.push("F0=" + (/^[0-9A-F]{4}$/.test(f("f0")) ? "0x" : "") + f("f0"));
  if (f("panel")) parts.push("PANEL=" + (/^[0-9A-F]{6}$/.test(f("panel")) ? "0x" : "") + f("panel"));
  return parts.join(" ");
}

// A link from the hub (id= in the URL) opens the editor directly when it
// names one catalog for sure: the software index in a listed range, and F0
// matched where it decides. An unlisted hardware index does not stop it: the
// software index picks the catalog either way. Anything to read or choose
// first, and finder=1 (the editor's way back), keeps the finder.
function linkedCatalog() {
  const params = new URLSearchParams(location.search);
  if (!params.has("id") || params.get("finder") === "1") return null;
  // A long link is logged without pv: the finder asks for the value lines.
  if (params.get("pl") && !params.get("pv")) return null;
  const v = {};
  for (const key of Object.keys(fields)) v[key] = readField(key, fields[key].value);
  if (v.id === null) return null;
  const r = lookup(data, v.id, panelHw(v.id, v.hw, v.panel), v.sw, v.f0);
  const entry = r.kind === "family" ? (r.tokens.length === 1 ? r.tokens[0] : null)
    : r.kind === "unknown" || r.kind === "need-sw" ? null
    : r.how === "range" && (r.f0 === null || r.f0 === "matched") ? r : null;
  return entry && entry.catalog && entry.catalog.status === "ok" ? entry : null;
}

async function loadData() {
  for (const url of ["resolve.json", "../example/catalogs/resolve.json", RAW + "resolve.json"]) {
    try {
      const response = await fetch(url);
      if (response.ok) return await response.json();
    } catch { /* try the next source */ }
  }
  return null;
}

for (const radio of document.querySelectorAll('input[name="lang"]')) {
  radio.checked = radio.value === lang;
  radio.addEventListener("change", () => {
    lang = radio.value;
    try { localStorage.setItem("vitohome-lang", lang); } catch { /* not persisted */ }
    render();
  });
}
$("line").addEventListener("input", fromLine);
for (const input of Object.values(fields)) input.addEventListener("input", render);
fromQuery();
loadData().then((loaded) => {
  if (!loaded || loaded.schema !== 2) {
    $("result").replaceChildren(el("div", { class: "panel" }, el("h2", {}, "Lookup data unavailable"),
      el("p", {}, "resolve.json could not be loaded or has an unexpected format.")));
    return;
  }
  data = loaded;
  const direct = linkedCatalog();
  if (direct) {
    location.replace(editorUrl(direct.catalog.file, direct.token));
    return;
  }
  render();
});
fetchFirst(["probes.json", "../example/catalogs/probes.json", RAW + "probes.json"], true).then((loaded) => {
  probes = loaded;
  render();
});
