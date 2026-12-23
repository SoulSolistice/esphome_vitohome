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
// A device id has four digits: "20" on the way to "20CB" is none yet.
const readField = (key, text) => key === "f0" ? f0Value(text) : key === "panel" ? gwgPanel(text)
  : key === "id" && !/^\s*(?:0x)?[0-9a-f]{4}\s*$/i.test(text || "") ? null : parseHex(text, limits[key]);
const FIELD_HELP = {
  id: "Four hexadecimal digits, for example 20CB.",
  hw: "Up to two hexadecimal digits, for example 03.",
  sw: "Up to two hexadecimal digits, for example 51.",
  f0: "Four hexadecimal digits as logged (1E00), or up to three decimal ones (30).",
  gfa: "Up to two hexadecimal digits, for example 24.",
  panel: "Six hexadecimal digits as logged (0E0E03), BES or BEM.",
};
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
const productOf = (c) => (c.product && c.short ? c.product + " [" + c.short + "]" : c.product || c.short || "")
  .replace(/ mit /g, " with ").replace(/\bTyp\b/g, "type");
const note = (kind, ...children) => el("div", { class: "note " + kind }, ...children);

function openInEditorBtn(file, small = false, token = "") {
  return el("a", {
    class: small ? "btn btn-sm" : "btn btn-accent",
    href: editorUrl(file, token),
    target: "_blank",
    rel: "noopener"
  }, "Pick datapoints");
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

// *range* adds what tells the entries apart: "F0", or "SW" for the software index.
function tokenTable(entries, picked, range) {
  const head = el("tr", {}, el("th", {}, "Unit"));
  if (range) head.append(el("th", {}, range + " range"));
  head.append(el("th", {}, "Catalog"));
  const table = el("table", { class: "types" }, el("thead", {}, head));
  const body = el("tbody");
  for (const entry of entries) {
    const units = catalogName(entry.token, entry.catalog);
    const tokenCell = el("td", {}, units ? el("div", {}, units) : "",
      el("div", { class: "product" }, el("code", {}, entry.token), entry.catalog.short ? " · " + entry.catalog.short : ""));
    const row = el("tr", entry.token === picked ? { class: "picked" } : {}, tokenCell);
    if (range) {
      const span = range === "SW" ? entry.sw : entry.f0;
      // F0 in decimal, as Vitosoft lists it (the _30 of VScotHO1_200_30), the
      // software index as the hub logs it.
      const show = (n) => (range === "SW" ? hexOf(n, 2) : String(n));
      row.append(el("td", { class: "mono range", "data-range": range }, !span ? "any" : span[0] === span[1] ? show(span[0]) : show(span[0]) + "–" + show(span[1])));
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

// The protocols of the device ids: one line per order of trying them. Where
// each comes from is folded away.
function protocolNote(keys, wizard = false) {
  const orders = new Map();
  for (const key of keys) {
    const order = protocolsOf(key).protocols.join(", then ");
    orders.set(order, [...(orders.get(order) || []), key]);
  }
  const lines = [];
  const reasons = [];
  let unsure = false;
  for (const [order, ids] of orders) {
    const all = ids.map(protocolsOf);
    const guessed = all.some((d) => d.guess || d.source === "guess");
    const confirmed = all.every((d) => (d.confirmed || []).includes(d.protocols[0]));
    unsure = unsure || guessed;
    lines.push(el("p", {}, el("strong", {}, orders.size > 1 ? "0x" + ids.join(", 0x") + ": " : "Protocol: "), order,
      confirmed ? " (confirmed on a unit)" : guessed ? " (a guess from the controller's generation)" : "", "."));
    ids.forEach((id, i) => {
      const d = all[i];
      reasons.push(el("li", {}, "0x" + id + ": ",
        d.guess ? "not in the device listing; the usual order."
          : (d.source === "guess" ? "no unit or table backs it yet." : "source " + d.source + (d.reports ? "; confirmed by " + d.reports.join(", ") : "") + ".") +
            (d.note ? " " + d.note : "")));
    });
  }
  const { protocols } = protocolsOf(keys[0]);
  const others = protocols.slice(1).join(", then ");
  if (!wizard) {
    lines.push(el("p", {}, "Set ", el("code", {}, "viessmann_protocol: \"" + protocols[0] + "\""), " in the ",
      el("a", { href: BASE_FIRMWARE }, "base firmware"), ".", others ? " If the log shows no link after 90 s, try " + others + "." : ""));
  } else if (orders.size === 1 && others) {
    lines.push(el("p", {}, "If the log shows no link after 90 s, try " + others + "."));
  }
  return note(unsure ? "warn-note" : "", ...lines, el("details", {}, el("summary", {}, "Why?"), el("ul", {}, ...reasons)));
}

// The protocol a firmware for these device ids starts with. GWG units talk
// nothing else and no other unit talks GWG, so only GWG ids alone pick it.
// Among the others: the first one all of them talk.
function startProtocol(ids) {
  const lists = ids.map((id) => protocolsOf(id).protocols);
  const others = lists.filter((p) => p[0] !== "GWG");
  if (lists.length && !others.length) return "GWG";
  return ["P300", "KW"].find((p) => others.every((list) => list.includes(p))) || "P300";
}

// The device listing as the finder's list: one group per product family
// (Vitodens, Vitocal, Vitotronic, ...), one entry per device id, named by its
// products.
function deviceGroups() {
  const groups = new Map();
  for (const [id, d] of Object.entries((data && data.devices) || {})) {
    const products = d.products || [];
    const family = (products[0] || "").match(/^Vito[a-z]+/i);
    const group = family ? family[0] : "Other";
    const unit = products.join(" / ") || d.controller || "0x" + id;
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group).push({ id, unit });
  }
  for (const entries of groups.values()) entries.sort((a, b) => a.unit.localeCompare(b.unit));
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
    rows.push({ text, name: unitsOf(t.product) || t.short || token, ids: ids[token] });
  }
  for (const [id, d] of Object.entries(data.devices || {})) {
    const text = [d.controller, ...(d.products || [])].filter(Boolean).join(" · ");
    rows.push({ text, name: (d.products || [])[0] || d.controller, ids: new Set([id]) });
  }
  return rows;
}

// Whether a word of the search is in the text. A type number stands for its
// series too: "200-W" on the boiler is "200" or "2xx-W/F" in the lists, which
// often leave out the gas units' -W (wall) and -F (floor).
function wordMatches(text, word) {
  if (text.includes(word)) return true;
  const m = /^(\d)(\d\d)(?:-?([a-z]))?$/.exec(word);
  if (!m) return false;
  const variant = !m[3] ? "" : /[wf]/.test(m[3]) ? "(?![\\da-z]|-[^wf])" : "-(?:[a-z]/)*" + m[3];
  return new RegExp("(?<!\\d)(?:" + m[1] + m[2] + "|" + m[1] + "xx|xxx)" + variant).test(text);
}

const wordsOf = (query) => query.toLowerCase().split(/\s+/).filter(Boolean);
const matchesAll = (text, words) => words.every((word) => wordMatches(text.toLowerCase(), word));

function matchUnits(rows, query) {
  const words = wordsOf(query);
  const found = new Map();
  if (!words.length) return found;
  for (const row of rows) {
    if (!matchesAll(row.text, words)) continue;
    for (const id of row.ids) {
      if (!found.has(id)) found.set(id, []);
      if (!found.get(id).includes(row.name)) found.get(id).push(row.name);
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
      options.append(el("option", { value: entry.id }, entry.unit));
      listed.set(entry.id, entry);
    }
    pick.append(options);
  }
  const query = el("input", { id: "unit", type: "search", spellcheck: "false", placeholder: "Vitodens 300, HO1, Vitocal 222-S, …", autocomplete: "off" });
  const unknown = el("input", { id: "unit-unknown", type: "checkbox" });
  const matches = el("div");
  const protocol = el("select", { id: "protocol" });
  for (const p of ["P300", "KW", "GWG"]) protocol.append(el("option", { value: p }, p));
  const protocolHelp = el("div");
  const which = el("div"); // per controller, folded with the list of them
  const board = el("select", { id: "board" });
  for (const [key, b] of Object.entries(SETUP_BOARDS)) board.append(el("option", { value: key }, b.label));
  const rx = el("input", { id: "rx", value: SETUP_BOARDS.esp32c3.rx });
  const tx = el("input", { id: "tx", value: SETUP_BOARDS.esp32c3.tx });
  const name = el("input", { id: "devname", value: "viessmann-optolink" });
  const ssid = el("input", { id: "ssid-secret", value: "wifi_ssid" });
  const password = el("input", { id: "password-secret", value: "wifi_password" });
  const write = el("button", { type: "button", class: "btn btn-accent" }, "Write the setup firmware");
  const output = el("div", { tabindex: "-1" });
  // In page order: the first wrong one gets the focus.
  const inputs = { rx, tx, deviceName: name, ssidSecret: ssid, passwordSecret: password };
  const errors = {};
  for (const [key, input] of Object.entries(inputs)) {
    errors[key] = el("p", { class: "field-help", id: input.getAttribute("id") + "-error" });
    input.setAttribute("aria-describedby", errors[key].getAttribute("id"));
  }
  let picked = [];
  let writes = 0;

  const pickedIds = () => picked.filter((p) => p.box.checked).map((p) => p.id);

  function updateProtocol() {
    const ids = pickedIds();
    protocolHelp.replaceChildren();
    which.replaceChildren();
    if (!ids.length) {
      protocolHelp.append(note("warn-note", el("p", {},
        "Without a unit the setup firmware starts with P300, which most Vitotronic units from the HC1/HC2/HO1 generation on talk; if the log shows no link after 90 s, try KW. Gas wall units with a VR20 control and a BEM, BES or BT2 panel talk GWG.")));
      protocol.value = "P300";
      return;
    }
    protocol.value = startProtocol(ids);
    const gwg = ids.filter((id) => startProtocol([id]) === "GWG");
    if (gwg.length && gwg.length < ids.length) {
      const old = el("button", { type: "button" }, "Mine is one of these");
      old.addEventListener("click", () => {
        for (const p of picked) p.box.checked = gwg.includes(p.id);
        updateProtocol();
      });
      protocolHelp.append(note("warn-note", el("p", {}, "Older gas wall units with a BEM, BES or BT2 operating panel match as well. They talk another protocol, GWG, which the others never do."),
        el("p", {}, old)));
    } else if (new Set(ids.map((id) => protocolsOf(id).protocols[0])).size > 1) {
      protocolHelp.append(note("", el("p", {}, protocol.value === "KW" ? "KW is the protocol all ticked units talk." : "The ticked units start with different protocols: narrow the list down if you can.")));
    }
    if (ids.length === 1) {
      protocolHelp.append(protocolNote(ids, true));
      return;
    }
    which.append(protocolNote(ids, true));
    if (protocol.value === "P300") protocolHelp.append(el("p", { class: "field-help" }, "If the log shows no link after 90 s, try KW."));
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
    const list = el("div");
    for (const [id, texts] of [...found.entries()].sort((a, b) => a[0].localeCompare(b[0])).slice(0, 24)) {
      const box = el("input", { type: "checkbox", id: "id-" + id });
      box.checked = true;
      box.addEventListener("change", updateProtocol);
      const probeList = probeListFor(id);
      // The listing's products, and what else matched where they do not.
      const own = (data.devices[id] || {}).products || [];
      const names = own.length && matchesAll(own.join(" "), wordsOf(query.value)) ? own : [...own.slice(0, 1), ...texts];
      list.append(el("label", { class: "unit-row", for: "id-" + id }, box, " ",
        el("code", {}, "0x" + id), " ", names.slice(0, 3).join(" / "),
        probeList ? el("span", { class: "product" }, " · " + probeList.reads.length + " setup reads") : ""));
      picked.push({ id, box });
    }
    if (found.size > 24) list.append(el("p", { class: "hint" }, found.size - 24 + " more device ids match; narrow the search."));
    if (found.size > 1) {
      matches.append(el("p", {}, found.size + " controllers match. That is fine: the firmware finds out which one yours is."),
        el("details", {}, el("summary", {}, "Which ones"), list, which));
    }
    updateProtocol();
  }

  // What was written is not what the inputs say any more.
  function changed(ev) {
    if (output.contains(ev.target)) return;
    for (const [key, input] of Object.entries(inputs)) {
      if (input !== ev.target && !(ev.target === board && (key === "rx" || key === "tx"))) continue;
      input.setAttribute("aria-invalid", "false");
      errors[key].textContent = "";
    }
    writes += 1;
    if (output.firstChild) output.replaceChildren(el("p", { class: "hint" }, "The choices changed: write the setup firmware again."));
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
    const opts = { board: board.value, protocol: protocol.value };
    for (const [key, input] of Object.entries(inputs)) opts[key] = input.value.trim();
    const wrong = setupInputErrors(opts);
    for (const [key, input] of Object.entries(inputs)) {
      input.setAttribute("aria-invalid", wrong[key] ? "true" : "false");
      errors[key].textContent = wrong[key] || "";
    }
    const firstWrong = Object.keys(inputs).find((key) => wrong[key]);
    if (firstWrong) {
      output.replaceChildren();
      inputs[firstWrong].focus();
      return;
    }
    const mine = ++writes;
    output.replaceChildren(el("p", {}, "Loading the base firmware…"));
    const base = await fetchFirst(BASE_SOURCES, false);
    if (mine !== writes) return;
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
    const unit = unknown.checked || !named ? "unknown unit" : (named + (ids.length ? " (0x" + ids.join(", 0x") + ")" : ""));
    const yaml = setupFirmwareYaml(base, { ...opts, unit, lists });
    const text = el("textarea", { class: "yaml-out", spellcheck: "false", readonly: "", "aria-label": "The setup firmware" });
    text.value = yaml;
    const copy = el("button", { type: "button" }, "Copy");
    copy.addEventListener("click", () => {
      navigator.clipboard.writeText(yaml).then(() => { copy.textContent = "Copied"; }, () => { copy.textContent = "Copy failed"; });
    });
    const file = opts.deviceName + ".yaml";
    const download = el("a", { class: "btn", download: file, href: URL.createObjectURL(new Blob([yaml], { type: "text/yaml" })) }, "Download " + file);
    output.replaceChildren(
      el("div", { class: "catalog-line" }, copy, download),
      text,
      note("warn-note",
        el("p", {}, el("strong", {}, "Check before you flash:")),
        el("ul", {},
          el("li", {}, "ESPHome 2026.12.0 or newer (the file says min_version)."),
          el("li", {}, "Your secrets.yaml has ", el("code", {}, opts.ssidSecret), ", ",
            el("code", {}, opts.passwordSecret), ", ", el("code", {}, "wifi_ap_password"), " and ",
            el("code", {}, "esphome-api"), "."),
          el("li", {}, "The pins match your wiring (RX ", el("code", {}, opts.rx), ", TX ", el("code", {}, opts.tx),
            "); ESPHome warns about strapping pins. The board's PlatformIO name is a generic one: change " + (SETUP_BOARDS[opts.board].esp8266 ? "board under esp8266:" : "esp32_board") + " if yours differs."),
          el("li", {}, "For the link as a notification in Home Assistant: after adopting the device, open its ESPHome integration entry, ",
            el("em", {}, "Configure"), ", and tick ", el("em", {}, "Allow the device to perform Home Assistant actions"),
            ", then press its ", el("em", {}, "Send finder link"), " button. Its ", el("em", {}, "Finder link"),
            " sensor shows the link to copy either way; the log has it too."),
          el("li", {}, protocol.value === "GWG"
            ? "GWG units have no display rules, so this firmware reads no setup values; the link picks the catalog, on 0x2053 by the operating unit (BES or BEM) as well."
            : lists.length
              ? "After the identification the hub reads the setup values of the controller it found and logs the finder link with them; open it, and the editor shows the datapoints of this setup."
              : "No probe list is known for these ids; the link picks the catalog."))));
    output.focus({ preventScroll: true });
    bringIntoView(output);
  });

  updateProtocol();
  const panel = el("div", { class: "panel" },
    el("h2", {}, "No identification yet? Write the setup firmware"),
    el("p", {}, "The setup firmware is the ", el("a", { href: BASE_FIRMWARE }, "base firmware"),
      " for your board and network, with the protocol set and, for P300 and KW, the reads that tell the editor which heating circuits, solar or extensions your unit has. It logs the identification and a link back here."),
    el("label", { for: "unit-pick" }, "1. Your unit: pick it from the list, or search for the product name from the boiler or the controller type from its type plate"),
    pick, query, el("label", { class: "inline" }, unknown, " I don't know"), matches,
    el("label", { for: "protocol" }, "Protocol"), protocol, protocolHelp,
    el("label", { for: "board" }, "2. ESP board"), board,
    el("div", { class: "fields two" },
      el("div", {}, el("label", { for: "rx" }, "Optolink RX pin"), rx, errors.rx),
      el("div", {}, el("label", { for: "tx" }, "Optolink TX pin"), tx, errors.tx)),
    el("label", { for: "devname" }, "3. Device name"), name, errors.deviceName,
    el("div", { class: "fields two" },
      el("div", {}, el("label", { for: "ssid-secret" }, "Wi-Fi SSID: !secret"), ssid, errors.ssidSecret),
      el("div", {}, el("label", { for: "password-secret" }, "Wi-Fi password: !secret"), password, errors.passwordSecret)),
    el("p", { class: "actions" }, write), output);
  panel.addEventListener("input", changed);
  panel.addEventListener("change", changed);
  return panel;
}

// Scrolls to a result that starts in the lower half of the window or below.
function bringIntoView(node) {
  if (node.getBoundingClientRect().top > window.innerHeight / 2) node.scrollIntoView({ block: "start" });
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

// Whether only the operating panel tells which catalog a 0x2053 has.
const panelOpen = (v) => v.id === GWG_PANEL_ID && v.panel === null && (v.hw === null || v.hw === 0x01 || v.hw === 0x02);

// A 0x2053 without its panel: the question instead of a match.
function panelQuestion() {
  const choice = (panel) => {
    const button = el("button", { type: "button", class: "btn-accent" }, panel);
    button.addEventListener("click", () => {
      fields.panel.value = panel;
      render();
    });
    return button;
  };
  return [el("h2", {}, "Your unit"), el("div", { class: "unit" }, "Gas wall unit, operating panel not known"),
    el("p", {}, "The catalogs of the BEM and the BES panel read and write other memory cells, and the hardware index does not tell the two apart. " +
      "Which name is on your panel?"),
    el("p", { class: "actions" }, choice("BEM"), choice("BES")),
    el("p", {}, "Or paste the hub's line with ", el("code", {}, "PANEL="), " above.")];
}

// A match: the unit, what its catalog holds, and the way on.
function matchHead(entry, ...badges) {
  const c = entry.catalog;
  const product = productOf(c);
  const units = catalogName(entry.token, c);
  const out = [el("h2", {}, "Your unit"), el("div", { class: "unit" }, units || entry.token)];
  if (c.entities) {
    out.push(el("p", {}, c.entities + " datapoints from Vitosoft's own data, ",
      el("a", { href: REPO + "/blob/main/scripts/README.md#checking-the-catalogs-against-the-raw-export" }, "compared with it field by field"),
      (c.found ? ", " + c.found + " of them corrected or added from reads on a real unit" : "") + ". " + (c.writes ? c.writes + " of them can change settings in the boiler." : "None of them changes anything in the boiler.")));
  }
  if (badges.length) out.push(el("div", {}, ...badges));
  if (c.status === "ok") out.push(el("p", { class: "actions" }, openInEditorBtn(c.file, false, entry.token)));
  return { head: out, facts: [el("p", {}, "Vitosoft's type ", el("code", {}, entry.token), product && product !== units ? ": " + product + "." : ".")] };
}

// What the hub logged came over the link, so its protocol is settled.
const cameFromHub = () => Boolean(pastedBefore.ident);

const detailsOf = (...children) => el("details", {}, el("summary", {}, "Details"), ...children.filter(Boolean));

function catalogBlock(entry) {
  const c = entry.catalog;
  const out = document.createDocumentFragment();
  if (c.status === "ok") {
    const gfa = gfaChoice(c, parseHex(fields.gfa.value, limits.gfa));
    let snippet = "packages:\n  catalog: !include catalogs/" + c.file + "\n";
    if (gfa && gfa.file) snippet += "  gfa: !include catalogs/" + gfa.file + "\n";
    const copy = el("button", { type: "button" }, "Copy");
    copy.addEventListener("click", () => {
      navigator.clipboard.writeText(snippet).then(() => { copy.textContent = "Copied"; }, () => { copy.textContent = "Copy failed"; });
    });
    out.append(el("details", {}, el("summary", {}, "Use the whole catalog instead"),
      el("p", {}, "Not both: the picked datapoints and the whole catalog have the same names. The hub polls all of them, " +
        "also those left disabled in Home Assistant, which takes minutes per round and more memory than a small ESP has."),
      el("p", {}, "Save ", el("a", { href: REPO + "/blob/main/" + catalogPath(c.file) }, el("code", {}, catalogPath(c.file))),
        " (", el("a", { href: RAW + lang + "/" + c.file, download: c.file }, "raw"), ") in a ", el("code", {}, "catalogs/"),
        " folder next to your device's YAML and include it:"),
      el("pre", {}, snippet), copy,
      ...(gfa ? [gfaNote(gfa)] : [])));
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

// The start page's panel, built once: it keeps what was entered in it.
let start = null;

function render() {
  const out = $("result");
  const v = {};
  for (const key of Object.keys(fields)) {
    const text = fields[key].value.trim();
    v[key] = readField(key, fields[key].value);
    // The beginning of an id is not wrong, only not finished.
    const wrong = text !== "" && v[key] === null && !(key === "id" && /^(0x?)?[0-9a-f]{0,3}$/i.test(text));
    fields[key].setAttribute("aria-invalid", wrong ? "true" : "false");
    $(key + "-error").textContent = text !== "" && v[key] === null ? FIELD_HELP[key] : "";
    if (wrong) $("values").open = true;
  }
  const empty = Object.values(fields).every((f) => f.value.trim() === "");
  $("clear").hidden = empty && $("line").value.trim() === "";
  if (!data) {
    out.replaceChildren();
    return;
  }
  if (v.id === null && empty) {
    start = start || startPanel();
    if (out.firstChild !== start) out.replaceChildren(start);
    return;
  }
  out.replaceChildren();
  if (v.id === null) {
    out.append(el("div", { class: "panel" }, el("p", {}, "The device id picks the catalog: enter its four digits, or paste the hub's line.")));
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
  const protocol = cameFromHub() ? "" : protocolNote([idKey(v.id)]);
  if (r.kind === "family") {
    if (r.tokens.length === 1) {
      const { head, facts } = matchHead(r.tokens[0]);
      panel.append(...head, protocol, detailsOf(...facts, el("p", {}, "It is the only type with this device id.")), catalogBlock(r.tokens[0]));
      return;
    }
    if (r.tokens.every((t) => t.catalog.status === "skipped")) {
      panel.append(el("h2", {}, "There is no catalog for this unit"),
        el("p", {}, "None of the " + r.tokens.length + " device types with identification ", el("code", {}, idText),
          " has a datapoint the Optolink interface can drive."),
        el("details", {}, el("summary", {}, "The device types"), tokenTable(r.tokens, null)));
      return;
    }
    panel.append(el("h2", {}, "Cannot be narrowed down"), protocol,
      el("p", {}, r.tokens.length + " device types share identification ", el("code", {}, idText),
        ". They are told apart by a longer identification key, not by the hardware and software index the hub reads."),
      tokenTable(r.tokens, null));
    return;
  }
  if (r.kind === "need-sw") {
    panel.append(el("h2", {}, "Software index needed"), protocol,
      el("p", {}, "Identification ", el("code", {}, idText), " covers several device types. The hub logs the software index as ",
        el("code", {}, "SW="), ": paste that line above, or pick the row it falls into."),
      tokenTable(r.tokens, null, "SW"));
    return;
  }

  if (panelOpen(v)) {
    panel.append(...panelQuestion(), protocol);
    return;
  }

  const badges = [];
  const swRange = r.sw[0] === r.sw[1] ? hexOf(r.sw[0], 2) : hexOf(r.sw[0], 2) + "–" + hexOf(r.sw[1], 2);
  if (r.how === "floor") badges.push(badge("warn", "SW index not listed: nearest lower revision"));
  if (r.how === "lowest") badges.push(badge("warn", "SW index below all listed: lowest revision"));
  if (r.f0 === "missing" || r.f0 === "no-match") badges.push(badge("warn", "F0 decides: generic variant shown"));
  const { head, facts } = matchHead(r, ...badges);
  panel.append(...head, protocol);
  const unit = panelNote(v);
  if (unit) panel.append(unit);
  if (r.how === "range") {
    facts.push(el("p", {}, "Software index ", el("code", {}, hexOf(v.sw, 2)), " is in the range Vitosoft lists for it, " + swRange + "."));
  }

  if (r.how !== "range") {
    panel.append(note("warn-note", el("p", {},
      "Software index ", el("code", {}, hexOf(v.sw, 2)), " (" + v.sw + " decimal) is not listed for this device in the Vitosoft export. ",
      r.how === "floor"
        ? "The nearest lower listed revision is shown, on the assumption that a revision applies from its software index onwards."
        : "It is below every listed revision, so the lowest one is shown.",
      " Treat this as a starting point and verify values on the unit.")));
  }
  if (r.hwIgnored) {
    facts.push(el("p", {},
      "Hardware index ", el("code", {}, hexOf(v.hw, 2)), " is not in the export, which lists ",
      r.hwCatalogued.map((h) => "0x" + h).join(", "), " for this device. The software index picks the catalog either way."));
  }
  if (r.f0 !== null) {
    const variants = note(r.f0 === "matched" ? "" : "warn-note",
      el("p", {}, "For software index " + swRange + " this device has several variants, told apart by the F0 value the hub logs. ",
        ...(r.f0 === "matched"
          ? ["F0 " + r.f0Value + " selects the highlighted variant."]
          : r.f0 === "no-match" ? ["F0 " + r.f0Value + " is in none of the listed ranges; the generic variant is highlighted."]
          : ["Paste the whole line with ", el("code", {}, "F0="), " above. Until then the generic variant is highlighted."])),
      tokenTable([...r.candidates].sort((a, b) => (a.f0 ? a.f0[0] : -1) - (b.f0 ? b.f0[0] : -1)), r.token, "F0"));
    if (r.f0 === "matched") facts.push(variants); else panel.append(variants);
  }
  panel.append(setupNote(r), detailsOf(...facts), catalogBlock(r));
  if (r.unranged.length && r.how !== "range") {
    panel.append(note("", el("p", {}, "Same device id, but listed without a hardware/software range, so never selected automatically:"),
      tokenTable(r.unranged, null)));
  }
}

// What the operating unit did to the lookup (GWG 0x2053 only).
function panelNote(v) {
  if (v.id !== GWG_PANEL_ID || v.panel === null) return null;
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

// The identification in what the hub logs: its "Device:" line, or its link.
function parsePasted(pasted) {
  const parsed = parseIdentification(pasted);
  // Not the ")" or quote around it: the notification has the link in markdown.
  const link = /[?&]id=([0-9a-f]{4})[\w=&%-]*/i.exec(pasted);
  if (parsed.id !== null || !link) return parsed;
  const params = new URLSearchParams(link[0].slice(1));
  return { id: parseHex(params.get("id"), 0xffff), hw: parseHex(params.get("hw"), 0xff), sw: parseHex(params.get("sw"), 0xff),
    f0: params.get("f0"), gfa: parseHex(params.get("gfa"), 0xff), panel: params.get("panel") };
}

// The text the paste field last had an identification from, and that.
const pastedBefore = { text: "", ident: "" };
const identOf = (parsed) => Object.keys(fields).map((key) => parsed[key] ?? "").join("|");

function clearUnit() {
  for (const field of Object.values(fields)) field.value = "";
  setup.pl = setup.pv = "";
  pastedBefore.text = pastedBefore.ident = "";
}

function fromLine() {
  const pasted = $("line").value.trim();
  const parsed = parsePasted(pasted);
  const values = parseSetupLines(pasted);
  if (parsed.id !== null) {
    // A line with a device id is a whole identification. What it leaves out
    // is unknown: the F0, chip or setup values of the line before would pick
    // this one's catalog. The value lines pasted under the same line, or
    // anything else added to it, leave the unit as it is.
    const same = identOf(parsed) === pastedBefore.ident && (pasted.includes(pastedBefore.text) || values.pv);
    if (!same) clearUnit();
    pastedBefore.text = pasted;
    pastedBefore.ident = identOf(parsed);
  } else if (pastedBefore.ident && !values.pl && !values.pv && Object.values(parsed).every((value) => value === null)) {
    // Emptied, or a text that says nothing about a unit.
    clearUnit();
  }
  if (values.pl) {
    if (values.pl !== setup.pl) setup.pv = "";
    setup.pl = values.pl;
  }
  if (setup.pl && values.pv) setup.pv = values.pv;
  for (const key of Object.keys(fields)) {
    if (parsed[key] === null || parsed[key] === undefined) continue;
    fields[key].value = KEEP_TEXT.has(key) ? parsed[key] : parsed[key].toString(16).toUpperCase().padStart(widths[key], "0");
  }
  const problem = pasted && parsed.id === null && (!fields.id.value || Object.values(parsed).every((value) => value === null) && !values.pl && !values.pv)
    ? "No device id found in this text. The hub's line reads like Device: 0x20CB HW=0x03 SW=0x51."
    : values.pv && !setup.pl ? "These setup values need the link line the hub logs above them." : "";
  $("line").setAttribute("aria-invalid", problem ? "true" : "false");
  $("line-error").textContent = problem;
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
  if (!fields.id.value) return;
  $("line").value = pastedBefore.text = linkLine();
  pastedBefore.ident = identOf(parsePasted(pastedBefore.text));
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
// names one catalog for sure: the software index in a listed range, F0
// matched where it decides, and the panel of a 0x2053. An unlisted hardware
// index does not stop it: the software index picks the catalog either way.
// Anything to read or choose first, and finder=1 (the editor's way back), keeps
// the finder.
function linkedCatalog() {
  const params = new URLSearchParams(location.search);
  if (!params.has("id") || params.get("finder") === "1") return null;
  // A long link is logged without pv: the finder asks for the value lines.
  if (params.get("pl") && !params.get("pv")) return null;
  const v = {};
  for (const key of Object.keys(fields)) v[key] = readField(key, fields[key].value);
  if (v.id === null || panelOpen(v)) return null;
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
$("line").addEventListener("input", (ev) => {
  fromLine();
  if (ev.inputType === "insertFromPaste" && fields.id.value) bringIntoView($("result"));
});
$("clear").addEventListener("click", () => {
  $("line").value = "";
  clearUnit();
  fromLine();
  $("line").focus();
});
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
