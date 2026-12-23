// Setup data for the catalog finder and editor (docs/setup_identification.md).
//
// The setup firmware reads the datapoints Vitosoft's display rules test and
// logs them in the finder link: pl= names the probe list (probes.json), pv=
// carries the outcomes and bytes (components/vitohome/setup_probe.h). A
// catalog's <stem>.setup.json holds the rules (scripts/vitocatalog/setup.py).
// Here the two meet: the values decode, each rule holds or not, and the
// entities a holding rule hides are named with the reason.
"use strict";

const PROBE_OUTCOMES = ["answered", "refused", "silent"];

function base64urlDecode(text) {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
  const out = [];
  let bits = 0;
  let acc = 0;
  for (const ch of String(text || "")) {
    const v = alphabet.indexOf(ch);
    if (v < 0) return null;
    acc = (acc << 6) | v;
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      out.push((acc >> bits) & 0xff);
    }
  }
  return out;
}

// probes.json reads ("7700/1", "eeprom:05/1") -> their lengths.
function probeLength(key) {
  return parseInt(String(key).split("/")[1] || "1", 10);
}

// The probe list's reads and the link's pv -> { key: { outcome, bytes } }, or
// null when pv does not fit the list.
function decodeProbeValues(reads, pv) {
  const raw = base64urlDecode(pv);
  if (!raw || !Array.isArray(reads)) return null;
  const head = Math.ceil(reads.length / 4);
  if (raw.length < head) return null;
  const values = {};
  let at = head;
  for (let i = 0; i < reads.length; i++) {
    const code = (raw[Math.floor(i / 4)] >> (6 - 2 * (i % 4))) & 3;
    const outcome = PROBE_OUTCOMES[code] || "silent";
    if (outcome === "answered") {
      const n = probeLength(reads[i]);
      if (at + n > raw.length) return null;
      values[reads[i]] = { outcome, bytes: raw.slice(at, at + n) };
      at += n;
    } else {
      values[reads[i]] = { outcome, bytes: null };
    }
  }
  return at === raw.length ? values : null;
}

// The hub's log lines -> { pl, pv }: the link's pl= and pv=, or pv joined from
// the numbered "Setup values n/m:" lines of a link too long for one.
function parseSetupLines(text) {
  const out = { pl: null, pv: null };
  const pl = /[?&]pl=([A-Za-z0-9._-]+)/.exec(text || "");
  if (pl) out.pl = pl[1];
  const pv = /[?&]pv=([A-Za-z0-9_-]+)/.exec(text || "");
  if (pv) out.pv = pv[1];
  const parts = [];
  const re = /Setup values (\d+)\/(\d+):\s*([A-Za-z0-9_-]+)/g;
  let m;
  let total = 0;
  while ((m = re.exec(text || "")) !== null) {
    parts[parseInt(m[1], 10) - 1] = m[3];
    total = parseInt(m[2], 10);
  }
  if (!out.pv && total && parts.length === total && parts.every(Boolean)) out.pv = parts.join("");
  return out;
}

// A fact's value from the probe bytes: { value, outcome, plausible }. value is
// null when nothing usable was read.
function factValue(fact, values, gfa) {
  if (fact.probe === "gfa") {
    if (gfa === null || gfa === undefined || gfa === "") return { value: null, outcome: "unread" };
    return { value: typeof gfa === "number" ? gfa : parseInt(gfa, 16), outcome: "answered", plausible: true, source: "gfa" };
  }
  const read = values && values[fact.probe];
  if (!read) return { value: null, outcome: "unread" };
  if (read.outcome !== "answered") return { value: null, outcome: read.outcome };
  let value = 0;
  for (let i = fact.width - 1; i >= 0; i--) value = value * 256 + read.bytes[fact.offset + i];
  if (fact.mask !== undefined) value = (value >> fact.shift) & fact.mask;
  // KW answers an address the unit lacks with 0xFF in every byte: that is a
  // value only where it is one of the options.
  const field = read.bytes.slice(fact.offset, fact.offset + fact.width);
  const fill = field.every((b) => b === 0xff) && !(fact.options && Object.prototype.hasOwnProperty.call(fact.options, String(value)));
  return { value, outcome: "answered", plausible: !fill && isPlausible(fact, value), raw: read.bytes };
}

function isPlausible(fact, value) {
  if (fact.options) return Object.prototype.hasOwnProperty.call(fact.options, String(value));
  if (fact.borders) {
    const lo = parseFloat(fact.borders[0]);
    const hi = parseFloat(fact.borders[1]);
    if (!Number.isNaN(lo) && value < lo) return false;
    if (!Number.isNaN(hi) && value > hi) return false;
  }
  return true;
}

function factLabel(fact, value) {
  if (value === null || value === undefined) return "unknown";
  const label = fact.options && fact.options[String(value)];
  if (!label) return String(value);
  // The catalog's labels mostly start with the value already ("1: A1").
  return new RegExp(`^${value}\\b`).test(label) ? label : `${value} (${label})`;
}

// One test: true, false, or null when its fact is unknown.
function testHolds(test, known) {
  const v = known[test[0]];
  if (v === null || v === undefined) return null;
  return test[1] === "==" ? v === test[2] : v !== test[2];
}

// A rule: all tests (AND) or one (OR); null when unknown facts leave it open.
function ruleHolds(rule, known) {
  const results = rule.tests.map((t) => testHolds(t, known));
  if (rule.all) {
    if (results.includes(false)) return false;
    return results.includes(null) ? null : true;
  }
  if (results.includes(true)) return true;
  return results.includes(null) ? null : false;
}

// A rule as text. Tests of one datapoint read together: an OR of "=" is "is
// one of", an AND of "≠" "is none of".
function ruleText(rule, facts) {
  const byFact = new Map();
  for (const [tech, op, value] of rule.tests) {
    if (!byFact.has(tech)) byFact.set(tech, []);
    byFact.get(tech).push([op, value]);
  }
  const parts = [];
  for (const [tech, tests] of byFact) {
    const fact = facts[tech] || {};
    const name = fact.name || tech;
    const labels = tests.map(([, v]) => factLabel(fact, v));
    const ops = new Set(tests.map(([op]) => op));
    if (tests.length > 1 && ops.size === 1 && ops.has("==") && !rule.all) {
      parts.push(`${name} is one of ${labels.join(", ")}`);
    } else if (tests.length > 1 && ops.size === 1 && ops.has("!=") && rule.all) {
      parts.push(`${name} is none of ${labels.join(", ")}`);
    } else {
      parts.push(tests.map(([op], i) => `${name} ${op === "==" ? "=" : "≠"} ${labels[i]}`).join(rule.all ? " and " : " or "));
    }
  }
  return parts.join(rule.all ? " and " : " or ");
}

// The byte or bits a fact is read from. Several facts can share them: the
// export has other names and option lists for the same setting.
const fieldOf = (fact) => [fact.probe, fact.offset, fact.width, fact.mask, fact.shift].join("/");

// Whether the rules hide one of Vitosoft's rows, by which, or whether an
// unknown setting leaves it open.
function rowHidden(row, holds) {
  const holding = (rules) => rules.filter((r) => holds[r] === true);
  const own = holding(row.own);
  const chains = row.menus.map(holding);
  const byMenus = chains.length > 0 && chains.every((c) => c.length > 0);
  const reasons = [...own, ...(byMenus ? chains.flat() : [])];
  const unknown = (rules) => rules.some((r) => holds[r] === null);
  const mayHide = chains.length > 0 && row.menus.every((menu, i) => chains[i].length > 0 || unknown(menu));
  return { hidden: reasons.length > 0, reasons, open: !reasons.length && (unknown(row.own) || mayHide) };
}

// Everything the editor shows. overrides: { tech: value | "" } set by hand
// ("" forces unknown); one counts for every fact of the same field. Returns
// { facts: { tech: info }, hidden: Map(id -> [reasons]), open: count of
// entities a rule could hide once known }.
function evaluateSetup(sidecar, values, gfa, overrides = {}) {
  const facts = {};
  const known = {};
  const byHand = {};
  for (const [tech, value] of Object.entries(overrides)) {
    if ((sidecar.facts || {})[tech]) byHand[fieldOf(sidecar.facts[tech])] = value;
  }
  for (const [tech, fact] of Object.entries(sidecar.facts || {})) {
    const read = factValue(fact, values, gfa);
    let value = read.plausible === false ? null : read.value;
    let source = value === null ? null : read.source || "probe";
    const o = byHand[fieldOf(fact)];
    if (o !== undefined) {
      value = o === "" || o === null ? null : Number(o);
      if (value !== null && !Object.hasOwn(overrides, tech) && !isPlausible(fact, value)) value = null;
      source = value === null ? null : "manual";
    }
    known[tech] = value;
    facts[tech] = { ...read, fact, value, source };
  }
  const holds = {};
  for (const [rid, rule] of Object.entries(sidecar.rules || {})) holds[rid] = ruleHolds(rule, known);
  const hidden = new Map();
  let open = 0;
  for (const group of sidecar.hides || []) {
    // One field can have several rows, one per burner-control chip: one that is
    // shown keeps the entity.
    const rows = group.rows.map((row) => rowHidden(row, holds));
    if (rows.every((row) => row.hidden)) {
      const texts = [...new Set(rows.flatMap((row) => row.reasons))].map((r) => ruleText(sidecar.rules[r], sidecar.facts));
      for (const id of group.ids) hidden.set(id, texts);
    } else if (rows.every((row) => row.hidden || row.open)) {
      open += group.ids.length;
    }
  }
  return { facts, hidden, open };
}

// evaluateSetup's facts as the settings of the unit, one per field: its
// facts' techs, the name, the info that says most, and the options of all.
function settingsOf(facts) {
  const fields = new Map();
  for (const [tech, info] of Object.entries(facts)) {
    const key = fieldOf(info.fact);
    fields.set(key, [...(fields.get(key) || []), { tech, info }]);
  }
  const rank = ({ info }) => (info.value === null ? 0 : 1000) + Object.keys(info.fact.options || {}).length;
  const settings = [...fields.values()].map((group) => {
    const best = [...group].sort((a, b) => rank(b) - rank(a))[0];
    const names = [...new Set([best, ...group].map(({ tech, info }) => (info.fact.name || tech).trim()))];
    const options = {};
    for (const { info } of [best, ...group]) {
      for (const [value, label] of Object.entries(info.fact.options || {})) if (!Object.hasOwn(options, value)) options[value] = label;
    }
    // "(54) Solar control unit": the name with the coding address.
    return { techs: group.map(({ tech }) => tech), name: names.find((n) => n.startsWith("(")) || names[0], names, info: best.info, options };
  });
  const named = new Map();
  for (const s of settings) named.set(s.name, (named.get(s.name) || 0) + 1);
  for (const s of settings) if (named.get(s.name) > 1) s.name += ` · 0x${s.info.fact.probe.split("/")[0]}`;
  return settings.sort((a, b) => a.name.localeCompare(b.name));
}

// The units in Vitosoft's product text, without their controllers:
// "Vitodens 3xx-W/F mit Vitotronic 200 (Typ HO1C), Vitodens 2xx-W mit ..."
// is "Vitodens 3xx-W/F, Vitodens 2xx-W".
function unitsOf(product) {
  const parts = (product || "").split(/,(?=\s*Vito)/).map((part) => part.replace(/ mit .*$/, "").replace(/\bTyp\b/g, "type").trim());
  return [...new Set(parts)].join(", ");
}

// The VR20 catalogs have no product text: the operating unit is in the token.
const GWG_PANELS = { VBEM: "BEM panel", VBES: "BES panel", VWMS: "BES panel, wall-mounting base WMS", VBT2: "BT2 panel", BT2: "BT2 panel" };

// What a catalog is for, in the pages' words: the units, else the panel, else
// Vitosoft's short name, else "".
function catalogName(token, info) {
  const panel = /^GWG_([A-Z0-9]+)/.exec(token || "");
  return unitsOf(info.product) || (panel && GWG_PANELS[panel[1]] ? "Gas wall unit, " + GWG_PANELS[panel[1]] : "") || info.short || "";
}

// Boards the setup wizard offers: the values of example/vitohome-base.yaml's
// first substitution block, and the ESP8266, which swaps the esp32: block.
const SETUP_BOARDS = {
  esp32c3: { label: "ESP32-C3 (USB on the chip)", variant: "esp32c3", board: "esp32-c3-devkitm-1", logger: "USB_SERIAL_JTAG", rx: "GPIO05", tx: "GPIO02", lastPin: 21 },
  esp32s3: { label: "ESP32-S3 (USB on the chip)", variant: "esp32s3", board: "esp32-s3-devkitc-1", logger: "USB_SERIAL_JTAG", rx: "GPIO18", tx: "GPIO17", lastPin: 48 },
  esp32s2: { label: "ESP32-S2", variant: "esp32s2", board: "esp32-s2-saola-1", logger: "USB_CDC", rx: "GPIO18", tx: "GPIO17", lastPin: 46 },
  esp32c6: { label: "ESP32-C6", variant: "esp32c6", board: "esp32-c6-devkitc-1", logger: "USB_SERIAL_JTAG", rx: "GPIO5", tx: "GPIO4", lastPin: 30 },
  esp32: { label: "ESP32 (classic, USB via a UART bridge)", variant: "esp32", board: "esp32dev", logger: "UART0", rx: "GPIO16", tx: "GPIO17", lastPin: 39 },
  esp8266: { label: "ESP8266 (D1 mini)", esp8266: true, board: "d1_mini", rx: "GPIO13", tx: "GPIO15", lastPin: 17 },
};

// What ESPHome would refuse in the wizard's text inputs: { input: message },
// empty when all are good. opts as for setupFirmwareYaml.
function setupInputErrors(opts) {
  const board = SETUP_BOARDS[opts.board] || SETUP_BOARDS.esp32c3;
  const errors = {};
  if (!/^[a-z0-9_-]{1,31}$/.test(opts.deviceName)) {
    errors.deviceName = "1 to 31 characters: a-z, 0-9 and hyphens, for example viessmann-optolink.";
  }
  const pinNumber = (text) => {
    if (board.esp8266 && /^(D\d|RX|TX)$/.test(text)) return text;
    const m = /^(?:GPIO)?(\d{1,2})$/.exec(text);
    return m && Number(m[1]) <= board.lastPin ? Number(m[1]) : null;
  };
  for (const key of ["rx", "tx"]) {
    if (pinNumber(opts[key]) === null) errors[key] = `GPIO0 to GPIO${board.lastPin} on this board${board.esp8266 ? ", or its D name" : ""}.`;
  }
  if (!errors.rx && !errors.tx && pinNumber(opts.rx) === pinNumber(opts.tx)) errors.tx = "RX and TX need two different pins.";
  for (const key of ["ssidSecret", "passwordSecret"]) {
    if (!/^[A-Za-z0-9_-]+$/.test(opts[key])) {
      errors[key] = "The name of the entry in secrets.yaml, not the network name or password itself.";
    }
  }
  return errors;
}

// The setup firmware shows the finder link in a text sensor and sends it to
// Home Assistant as a notification, once Home Assistant is connected, and
// again on the button. Home Assistant drops a state over 255 characters.
const FINDER_LINK_NOTIFICATION = [
  "  # Shows the finder link in the \"Finder link\" text sensor, and sends it to",
  "  # Home Assistant as a notification. Home Assistant runs the notification",
  "  # only with \"Allow the device to perform Home Assistant actions\" on in the",
  "  # ESPHome integration's options for this device; the log has the link",
  "  # either way.",
  "  on_finder_link:",
  "    - text_sensor.template.publish:",
  "        id: finder_link",
  "        state: !lambda |-",
  "          if (url.size() <= 255)",
  "            return url;",
  "          return \"Too long for this field (\" + std::to_string(url.size()) + \" characters): copy the link from the device log\";",
  "    - wait_until:",
  "        condition:",
  "          api.connected:",
  "            state_subscription_only: true",
  "        timeout: 10min",
  "    - homeassistant.action:",
  "        action: persistent_notification.create",
  "        data:",
  "          notification_id: ${device_name}-finder-link",
  "          title: \"Viessmann setup\"",
  "          message: !lambda 'return \"The identification is done. [Open the catalog finder](\" + url + \") to pick the datapoints of this unit.\";'",
  "",
].join("\n");
const FINDER_LINK_TEXT = [
  "  - platform: template",
  "    id: finder_link",
  "    name: \"Finder link\"",
  "    icon: mdi:link-variant",
  "    entity_category: diagnostic",
  "",
].join("\n");
const FINDER_LINK_BUTTON = [
  "  - platform: vitohome",
  "    type: finder_link",
  "    name: \"Send finder link\"",
  "",
].join("\n");

// The setup firmware: example/vitohome-base.yaml with the wizard's choices
// and, for P300/KW, the probe lists. opts: { unit, deviceName, protocol,
// board (a SETUP_BOARDS key), rx, tx, ssidSecret, passwordSecret, lists:
// [{ device, id, reads }] (device null: any id) }.
function setupFirmwareYaml(base, opts) {
  const board = SETUP_BOARDS[opts.board] || SETUP_BOARDS.esp32c3;
  let text = String(base);
  const sub = (key, value) => {
    text = text.replace(new RegExp(`^(  ${key}: )("[^"]*"|\\S+)`, "m"), (_m, head) => head + value);
  };
  sub("device_name", opts.deviceName || "viessmann-optolink");
  sub("viessmann_protocol", `"${opts.protocol || "P300"}"`);
  sub("optolink_rx_pin", opts.rx || board.rx);
  sub("optolink_tx_pin", opts.tx || board.tx);
  if (board.esp8266) {
    text = text.replace(/^esp32:\n(?: {2}.*\n)+\n# esp8266:\n# {3}board: d1_mini\n/m, `esp8266:\n  board: ${board.board}\n`);
    text = text.replace(/^ {2}hardware_uart: \$\{logger_uart\}\n/m, "  baud_rate: 0 # the ESP8266's UART drives the Optolink\n");
    text = text.replace(/^ {2}(esp32_variant|esp32_board|logger_uart): .*\n/gm, "");
    text = text.replace(/^# {3}2\. Chip: (?:.*\n)+?(?=# {3}3\. )/m,
      "#   2. Chip: an ESP8266. Its heap is small: keep the catalog selection short.\n");
  } else {
    sub("esp32_variant", board.variant);
    sub("esp32_board", board.board);
    sub("logger_uart", board.logger);
  }
  text = text.replace("!secret wifi_ssid", `!secret ${opts.ssidSecret || "wifi_ssid"}`);
  text = text.replace("!secret wifi_password", `!secret ${opts.passwordSecret || "wifi_password"}`);
  const lists = opts.protocol === "GWG" ? [] : opts.lists || [];
  if (lists.length) {
    const block = ["  # After the identification, read what Vitosoft's display rules test and", "  # log it in the finder link. Lists from example/catalogs/probes.json.", "  setup_probe:"];
    for (const list of lists) {
      block.push(list.device ? `    - device: 0x${list.device}` : "    - # any other device id");
      block.push(`      list: ${list.id}`);
      const reads = list.reads.map((r) => `"${r}"`);
      const rows = [];
      let row = [];
      for (const r of reads) {
        if (row.length && (row.join(", ").length + r.length) > 80) {
          rows.push(row.join(", "));
          row = [];
        }
        row.push(r);
      }
      if (row.length) rows.push(row.join(", "));
      block.push(rows.length === 1 ? `      reads: [${rows[0]}]` : `      reads: [\n        ${rows.join(",\n        ")},\n      ]`);
    }
    text = text.replace(/^( {2}raw_queue_size: .*\n)/m, (line) => line + block.join("\n") + "\n");
  }
  text = text.replace(/\n\nbinary_sensor:\n/, "\n" + FINDER_LINK_NOTIFICATION + "\nbinary_sensor:\n");
  text = text.replace(/^button:\n/m, "button:\n" + FINDER_LINK_BUTTON);
  text = text.replace(/^text_sensor:\n/m, "text_sensor:\n" + FINDER_LINK_TEXT);
  const head = [
    "# Setup firmware from the vitohome catalog finder" + (opts.unit ? ` for: ${opts.unit}` : "") + ".",
    "# Flash it and follow the link it sends to Home Assistant as a notification",
    "# (or logs) after the identification: the catalog editor then shows the",
    "# datapoints of this setup.",
    "",
  ];
  return head.join("\n") + text;
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    base64urlDecode, decodeProbeValues, parseSetupLines, factValue, factLabel, ruleHolds, evaluateSetup, settingsOf, unitsOf, catalogName,
    SETUP_BOARDS, setupInputErrors, setupFirmwareYaml,
  };
}
