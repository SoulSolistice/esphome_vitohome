// Tabular catalog editor and YAML exporter for esphome_vitohome (web/editor.html).
"use strict";

const RAW_BASE = "https://raw.githubusercontent.com/SoulSolistice/esphome_vitohome/main/example/catalogs/";

// What tells a user what an entity is comes first: its name, unit, options
// and notes, then where it sits and how Home Assistant shows it, then what
// can be set. The wire details (address, length, offsets, masks, converters)
// come last.
const BASE_COLUMNS = [
  { key: "name",                label: "Name",              mono: false, editable: true },
  { key: "component",           label: "Component",         mono: true },
  { key: "unit_of_measurement", label: "Unit",              mono: true },
  { key: "_map_summary",        label: "Options / Codes",   mono: false, isMap: true },
  { key: "_notes",              label: "Notes / Comments",  mono: false },
  { key: "_setup",              label: "Hidden by setup",   mono: false },
  { key: "group",               label: "Group",             mono: false },
  { key: "_tags",               label: "Tags",              mono: true },
  { key: "icon",                label: "Icon",              mono: true },
  { key: "device_class",        label: "Device Class",      mono: true },
  { key: "entity_category",     label: "Category",          mono: true },
  { key: "update_interval",     label: "Update Interval",   mono: true,  editable: true, interval: true },
  { key: "min_value",           label: "Min Value",         mono: true,  editable: true, numeric: true },
  { key: "max_value",           label: "Max Value",         mono: true,  editable: true, numeric: true },
  { key: "step",                label: "Step",              mono: true,  editable: true, numeric: true },
  { key: "mode",                label: "Mode",              mono: true },
  { key: "on_value",            label: "On Value",          mono: true },
  { key: "off_value",           label: "Off Value",         mono: true },
  { key: "accuracy_decimals",   label: "Decimals",          mono: true,  numeric: true },
  { key: "state_class",         label: "State Class",       mono: true },
  { key: "disabled_by_default", label: "Default Disabled",  mono: true },
  { key: "id",                  label: "ID",                mono: true },
  { key: "address",             label: "Address",           mono: true,  numericHex: true },
  { key: "access",              label: "Access",            mono: true },
  { key: "type",                label: "Type",              mono: true },
  { key: "length",              label: "Length",            mono: true,  numeric: true },
  { key: "byte_offset",         label: "Byte Offset",       mono: true,  numeric: true },
  { key: "byte_length",         label: "Byte Length",       mono: true,  numeric: true },
  { key: "status_offset",       label: "Status Offset",     mono: true,  numeric: true },
  { key: "bit_mask",            label: "Bit Mask",          mono: true,  numericHex: true },
  { key: "converter",           label: "Converter",         mono: true },
  { key: "scale",               label: "Scale",             mono: true,  numeric: true },
  { key: "value_offset",        label: "Value Offset",      mono: true,  numeric: true },
  { key: "signed",              label: "Signed",            mono: true },
  { key: "_filters",            label: "Filters",           mono: true,  isMap: true }
];

function unquoteYaml(val) {
  const t = val.trim();
  if (t.length >= 2 && t.startsWith('"') && t.endsWith('"')) {
    return t.slice(1, -1).replace(/\\(["\\])/g, "$1");
  }
  if (t.length >= 2 && t.startsWith("'") && t.endsWith("'")) {
    return t.slice(1, -1).replace(/''/g, "'");
  }
  return t;
}

function splitValAndComment(rawVal) {
  let inSingle = false;
  let inDouble = false;
  for (let i = 0; i < rawVal.length; i++) {
    const ch = rawVal[i];
    if (ch === "'" && !inDouble) inSingle = !inSingle;
    else if (ch === '"' && !inSingle) inDouble = !inDouble;
    else if (ch === "#" && !inSingle && !inDouble && (i === 0 || /\s/.test(rawVal[i - 1]))) {
      return {
        value: rawVal.slice(0, i).trim(),
        comment: rawVal.slice(i + 1).trim()
      };
    }
  }
  return { value: rawVal.trim(), comment: "" };
}

// The `# vito:` line the generator writes above an entity: Vitosoft's own
// grouping, e.g. "circuit=hk1,dhw level=td overview quickcheck trend". Each
// becomes one tag ("hk1", "dhw", "level=td", "overview", ...), in TAG_ORDER.
// "gfa=20,24" names the burner-control chips a GFA datapoint is listed for;
// those go to the chip filter (gfaChips), not to the tags.
const TAG_LINE = /^\s*#\s*vito:\s*(.*)$/;
// The first line of an entity the generator writes commented out (a procedure
// that resets or deletes).
const COMMENTED_ENTITY = /^\s*#\s*-\s+platform:/;
// Sections whose entities the generator builds from others (composite.py).
const COMPOSITE_DOMAINS = new Set(["water_heater", "climate"]);
// Entity keys whose nested lines are exported as written and not parsed.
const RAW_BLOCK_KEYS = new Set(["set_action", "operating_mode", "parts"]);
const TAG_LABELS = {
  hk1: "HC1", hk2: "HC2", hk3: "HC3", hk4: "HC4", hk5: "HC5", hk6: "HC6",
  dhw: "DHW", solar: "Solar", boiler: "Boiler", cascade: "Cascade", mbus: "M-Bus",
  gfa: "Burner control",
  overview: "Overview", quickcheck: "Quick check", trend: "Trend", "level=td": "Service level"
};
const TAG_ORDER = Object.keys(TAG_LABELS);

function parseTagLine(text) {
  const tags = [];
  const gfaChips = [];
  for (const word of text.trim().split(/\s+/)) {
    if (word.startsWith("circuit=")) tags.push(...word.slice(8).split(",").filter(Boolean));
    else if (word.startsWith("gfa=")) gfaChips.push(...word.slice(4).split(",").filter(Boolean).map((c) => c.toUpperCase()));
    else if (word) tags.push(word);
  }
  return { tags, gfaChips };
}

// `access: gfa`: read in the burner control's own address space (0x6B). Its
// chips (gfaChips) are those whose Vitosoft menu lists it; none means any.
function isGfaEntity(ent) {
  return ent.props.access === "gfa";
}

// Whether the chip filter keeps an entity: everything but a GFA datapoint
// listed for other chips only.
function matchesGfaChip(ent, chip) {
  return !chip || !ent.gfaChips || ent.gfaChips.length === 0 || ent.gfaChips.includes(chip);
}

function sortTags(tags) {
  const rank = (t) => (TAG_ORDER.includes(t) ? TAG_ORDER.indexOf(t) : TAG_ORDER.length);
  return [...tags].sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
}

// A `type: action` button RUNS a procedure on the controller when pressed
// (Vitosoft Remote_Procedure_Call). The catalog ships it disabled, and the
// export keeps it that way.
function isActionEntity(ent) {
  return ent.component === "button" && ent.props.type === "action";
}

// The platforms that change something in the controller.
const WRITE_PLATFORMS = new Set(["button", "climate", "number", "select", "switch", "text", "water_heater"]);
const writes = (ent) => WRITE_PLATFORMS.has(ent.component);

// Parses an esphome_vitohome catalog YAML into structured entities while
// preserving raw YAML lines and YAML anchors for lossless export.
function parseCatalogYaml(yamlText) {
  const lines = String(yamlText || "").replace(/\r\n/g, "\n").split("\n");
  const parsedEntities = [];
  const anchors = {};

  let currentDomain = null;
  let currentGroup = "";
  let pendingComments = [];
  let currentEntity = null;
  let inNestedMap = null;
  // A blank line was seen inside the current entity (see the loop).
  let blankInEntity = false;
  // Inside a block kept as raw lines (RAW_BLOCK_KEYS, `|-` lambdas).
  let rawBlock = false;

  const finalizeEntity = () => {
    if (!currentEntity) return;
    while (currentEntity.rawLines.length && currentEntity.rawLines[currentEntity.rawLines.length - 1].trim() === "") {
      currentEntity.rawLines.pop();
    }
    const mapEntries = currentEntity.mapEntries;
    if (mapEntries.length > 0) {
      currentEntity.props._map_summary = mapEntries.map((m) => m.key + ": " + m.val).join("\n");
    } else if (currentEntity.usesAnchor) {
      const ref = anchors[currentEntity.usesAnchor];
      if (ref && ref.mapEntries) {
        currentEntity.props._map_summary = "*" + currentEntity.usesAnchor + " (" + ref.mapEntries.length + " entries)\n" +
          ref.mapEntries.map((m) => m.key + ": " + m.val).join("\n");
      } else {
        currentEntity.props._map_summary = "*" + currentEntity.usesAnchor;
      }
    }
    if (currentEntity.filterEntries.length > 0) {
      currentEntity.props._filters = currentEntity.filterEntries.join("\n");
    }
    // A burner-control datapoint gets the "gfa" tag whether or not a chip menu
    // lists it; the Tags column shows its chips.
    if (isGfaEntity(currentEntity)) {
      currentEntity.tags = sortTags([...currentEntity.tags, "gfa"]);
      const chips = currentEntity.gfaChips.length ? "=" + currentEntity.gfaChips.join(",") : "";
      currentEntity.props._tags = currentEntity.tags.map((t) => (t === "gfa" ? "gfa" + chips : t)).join(" ");
    }
    currentEntity.props._notes = currentEntity.notes.join("\n");
    parsedEntities.push(currentEntity);
    currentEntity = null;
    inNestedMap = null;
    blankInEntity = false;
    rawBlock = false;
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!currentDomain) {
      const domainMatch = /^([a-z_]+):\s*$/.exec(line);
      if (domainMatch) {
        currentDomain = domainMatch[1];
        currentGroup = "";
        pendingComments = [];
      }
      continue;
    }

    if (/^#/.test(line)) {
      finalizeEntity();
      continue;
    }

    const domainMatch = /^([a-z_]+):\s*$/.exec(line);
    if (domainMatch) {
      finalizeEntity();
      currentDomain = domainMatch[1];
      currentGroup = "";
      pendingComments = [];
      continue;
    }

    const groupMatch = /^\s*#\s*---\s*(.+?)\s*---\s*$/.exec(line);
    if (groupMatch) {
      finalizeEntity();
      currentGroup = groupMatch[1].trim();
      pendingComments = [];
      continue;
    }

    // A blank line does not end an entity: valid YAML may hold one between
    // its keys, and ending there dropped every key after it from the export.
    // The next entity, a section or a group ends it; a comment after a blank
    // line belongs to the next entity, as the generator writes them.
    if (trimmed === "") {
      if (currentEntity) blankInEntity = true;
      // The blank line ends a commented-out entity: its lines and its warning
      // are not the next one's.
      else if (pendingComments.some((c) => COMMENTED_ENTITY.test(c))) pendingComments = [];
      continue;
    }

    if (trimmed.startsWith("#") && blankInEntity) finalizeEntity();

    if (trimmed.startsWith("#")) {
      // The tag line stays in the raw lines (an export keeps it) but is no note.
      if (TAG_LINE.test(line) && !currentEntity) {
        pendingComments.push(line);
        continue;
      }
      const cleanComment = trimmed.replace(/^#\s?/, "");
      if (currentEntity) {
        currentEntity.rawLines.push(line);
        currentEntity.notes.push(cleanComment);
      } else {
        pendingComments.push(line);
      }
      continue;
    }

    // Catalog entities start with "- platform:", GFA companion overrides with
    // "- id: !extend ...".
    if (/^\s*-\s+(platform|id):\s*/.test(line)) {
      finalizeEntity();
      const tagLine = pendingComments.map((c) => TAG_LINE.exec(c)).find(Boolean);
      const parsedTags = tagLine ? parseTagLine(tagLine[1]) : { tags: [], gfaChips: [] };
      const tags = sortTags(parsedTags.tags);
      const preNotes = pendingComments.filter((c) => !TAG_LINE.test(c)).map((c) => c.trim().replace(/^#\s?/, ""));
      currentEntity = {
        index: parsedEntities.length,
        selected: false,
        component: currentDomain,
        group: currentGroup,
        preComments: [...pendingComments],
        rawLines: [line],
        tags,
        gfaChips: parsedTags.gfaChips,
        props: {
          component: currentDomain,
          group: currentGroup,
          _tags: tags.join(" ")
        },
        mapName: null,
        mapEntries: [],
        filterEntries: [],
        definesAnchor: null,
        anchorBlockLines: [],
        usesAnchor: null,
        notes: [...preNotes],
        originalProps: {},
        modifiedProps: {}
      };
      const first = /^\s*-\s+([a-zA-Z0-9_]+):\s*(.*)$/.exec(line);
      if (first[1] !== "platform") currentEntity.props[first[1]] = unquoteYaml(splitValAndComment(first[2]).value);
      pendingComments = [];
      inNestedMap = null;
      continue;
    }

    if (!currentEntity) continue;
    blankInEntity = false;
    currentEntity.rawLines.push(line);

    // Lambdas (`|-` blocks) and automations (set_action, operating_mode) are
    // exported as written; their lines are no options or filters.
    if (rawBlock) {
      if (/^\s*/.exec(line)[0].length > 4) continue;
      rawBlock = false;
    }

    // A block list (`filters:` and its `- multiply: 0.1` items) is not a map of
    // options or codes; it gets its own column.
    if (inNestedMap && /^\s{6,}-\s+/.test(line)) {
      const { value: item } = splitValAndComment(line.trim().replace(/^-\s+/, ""));
      currentEntity.filterEntries.push(inNestedMap === "filters" ? item : inNestedMap + ": " + item);
      continue;
    }

    if (inNestedMap && /^\s{6,}([^:]+):\s*(.*)$/.test(line)) {
      const m = /^\s{6,}([^:]+):\s*(.*)$/.exec(line);
      const mk = m[1].trim();
      const { value: mv } = splitValAndComment(m[2]);
      currentEntity.mapEntries.push({ key: mk, val: unquoteYaml(mv) });
      if (currentEntity.definesAnchor && inNestedMap === currentEntity.anchorKey) {
        currentEntity.anchorBlockLines.push(line);
      }
      continue;
    } else {
      inNestedMap = null;
    }

    const propMatch = /^\s{4}([a-zA-Z0-9_]+):\s*(.*)$/.exec(line);
    if (propMatch) {
      const key = propMatch[1];
      const rawRest = propMatch[2];
      const { value: valPart, comment: inlineComm } = splitValAndComment(rawRest);
      if (inlineComm) {
        currentEntity.notes.push(key + ": " + inlineComm);
      }
      if (RAW_BLOCK_KEYS.has(key) || /^[|>][-+]?$/.test(valPart)) {
        if (valPart !== "") currentEntity.props[key] = valPart;
        rawBlock = true;
        continue;
      }

      if (valPart === "" || valPart.startsWith("&") || valPart.startsWith("*")) {
        // mapName names the alias line export expands; a later `filters:` block
        // must not take it over.
        if (key !== "filters") currentEntity.mapName = key;
        if (valPart.startsWith("&")) {
          const anchorName = valPart.slice(1).trim();
          currentEntity.definesAnchor = anchorName;
          currentEntity.anchorKey = key;
          currentEntity.anchorBlockLines = [line];
          anchors[anchorName] = currentEntity;
          inNestedMap = key;
        } else if (valPart.startsWith("*")) {
          currentEntity.usesAnchor = valPart.slice(1).trim();
        } else {
          inNestedMap = key;
        }
      } else {
        currentEntity.props[key] = unquoteYaml(valPart);
      }
    }
  }

  finalizeEntity();
  return { entities: parsedEntities, anchors };
}

// Generates a new ESPHome YAML containing only the selected entities,
// omitting `disabled_by_default: true` (except on action buttons) and
// promoting YAML anchors if needed.
// The entities an entity names in its lambdas (`id(x)`): a composite such as
// the DHW water_heater needs them in the same config.
function dependencyIds(ent) {
  const ids = new Set();
  for (const line of ent.rawLines) for (const m of line.matchAll(/\bid\(([A-Za-z0-9_]+)\)/g)) ids.add(m[1]);
  ids.delete(ent.props.id);
  return ids;
}

// Heads the list of what was edited, by which a selection opened again tells a
// user's name from an old catalog's.
const EDITED = "# Edited in the editor:";

function buildExportYaml(allEntities, anchorRegistry, meta = {}) {
  const chosen = allEntities.filter((e) => e.selected);
  if (chosen.length === 0) return "";
  const byId = new Map(allEntities.filter((e) => e.props.id).map((e) => [e.props.id, e]));
  const takenAlong = [];
  for (const ent of chosen) {
    for (const id of dependencyIds(ent)) {
      const dep = byId.get(id);
      if (dep && !dep.selected && !takenAlong.includes(dep)) takenAlong.push(dep);
    }
  }
  const selected = [...chosen, ...takenAlong].sort((a, b) => a.index - b.index);

  const fileLabel = meta.file || "local YAML";
  const langLabel = meta.lang || "de";
  const actionCount = selected.filter(isActionEntity).length;
  const gfaCount = selected.filter(isGfaEntity).length;

  const out = [
    "# ============================================================",
    `# Custom vitohome catalog export from: ${fileLabel} (${langLabel})`,
    `# Selected entities: ${selected.length} / ${allEntities.length}`,
    "# Note: 'disabled_by_default: true' has been omitted so all",
    "# selected entities are enabled by default in Home Assistant."
  ];
  if (takenAlong.length > 0) {
    out.push(`# Taken along, used by a selected entity: ${takenAlong.map((e) => e.props.id).join(", ")}.`);
  }
  if (actionCount > 0) {
    out.push(
      `# Except: ${actionCount} action button(s) (type: action) keep it. Pressing`,
      "# one RUNS a procedure on the controller -- some clear a history, some",
      "# reset settings or codings. Enable each in Home Assistant only once you",
      "# know what it does."
    );
  }
  const extended = selected.map(extendedId).filter(Boolean);
  if (extended.length > 0) {
    out.push(
      "# Include it next to the selection from your unit's catalog. ESPHome stops",
      "# unless that one holds the entities extended here:",
      `# ${extended.join(", ")}`
    );
  }
  if (meta.setup && meta.setup.length) out.push(...meta.setup);
  const edits = selected.map((e) => [e.props.id, [...new Set([...(e.recorded || []), ...Object.keys(e.modifiedProps)])]]).filter(([id, keys]) => id && keys.length);
  if (edits.length) out.push(EDITED, ...edits.map(([id, keys]) => `#   ${id}: ${keys.join(", ")}`));
  if (gfaCount > 0) {
    out.push(
      `# ${gfaCount} burner-control datapoint(s) (access: gfa) are read in the burner`,
      "# control's own address space: the hub needs protocol KW or P300.",
      meta.gfaChip
        ? `# Picked for burner-control chip 0x${meta.gfaChip} (the hub logs it as GFA=0x..).`
        : "# Their `gfa=` tags name the chips each is listed for; keep your unit's."
    );
  }
  out.push("# ============================================================", "");

  const byDomain = new Map();
  for (const ent of selected) {
    if (!byDomain.has(ent.component)) byDomain.set(ent.component, []);
    byDomain.get(ent.component).push(ent);
  }

  const emittedAnchors = new Set();

  for (const [domain, domainEntities] of byDomain.entries()) {
    out.push(`${domain}:`);
    let lastGroup = null;

    for (const ent of domainEntities) {
      if (ent.group && ent.group !== lastGroup) {
        out.push(`  # --- ${ent.group} ---`);
        lastGroup = ent.group;
      }

      for (const pre of ent.preComments) {
        out.push(pre);
      }

      if (ent.definesAnchor) {
        emittedAnchors.add(ent.definesAnchor);
      }

      const updatedKeys = new Set();
      const keepDisabled = isActionEntity(ent);
      for (const rawLine of ent.rawLines) {
        if (!keepDisabled && /^\s*disabled_by_default:\s*true\b/i.test(rawLine)) {
          continue;
        }

        if (ent.usesAnchor && !emittedAnchors.has(ent.usesAnchor)) {
          const aliasLineRegex = new RegExp(`^\\s{4}${ent.mapName}:\\s*\\*${ent.usesAnchor}\\b`);
          if (aliasLineRegex.test(rawLine)) {
            const sourceAnchorEnt = anchorRegistry && anchorRegistry[ent.usesAnchor];
            if (sourceAnchorEnt && sourceAnchorEnt.anchorBlockLines.length > 0) {
              for (const bLine of sourceAnchorEnt.anchorBlockLines) {
                out.push(bLine);
              }
              emittedAnchors.add(ent.usesAnchor);
              continue;
            }
          }
        }

        const propMatch = /^(\s{4})([a-zA-Z0-9_]+):(\s*)(.*)$/.exec(rawLine);
        if (propMatch) {
          const propKey = propMatch[2];
          if (Object.prototype.hasOwnProperty.call(ent.modifiedProps, propKey)) {
            updatedKeys.add(propKey);
            const newVal = ent.modifiedProps[propKey];
            if (newVal === "") continue;
            const formattedVal = propKey === "name"
              ? `"${newVal.replace(/[\\"]/g, "\\$&")}"`
              : newVal;
            out.push(`${propMatch[1]}${propKey}: ${formattedVal}`);
            continue;
          }
        }

        out.push(rawLine);
      }

      for (const [modKey, modVal] of Object.entries(ent.modifiedProps)) {
        if (!updatedKeys.has(modKey) && modVal !== "") {
          out.push(`    ${modKey}: ${modVal}`);
        }
      }

      out.push("");
    }
  }

  return out.join("\n").trimEnd() + "\n";
}

// Only catalog names ("v200kw1.yaml", "gfa/chip_20.yaml") and the two
// languages are ever fetched or linked, wherever the value came from (URL
// parameter, dropdown, stored preference).
function catalogFileOrEmpty(name) {
  const s = String(name || "");
  return /^(gfa\/)?[A-Za-z0-9_.-]+\.ya?ml$/.test(s) && !s.includes("..") ? s : "";
}

function langOrNull(lang) {
  return lang === "de" || lang === "en" ? lang : null;
}

// "<lang>/<file>" below example/catalogs/, each segment URL-encoded.
function catalogPath(lang, file) {
  return [lang, ...file.split("/")].map(encodeURIComponent).join("/");
}

// The scale of each converter a number can have (CONVERTERS in
// components/vitohome/__init__.py).
const CONVERTER_SCALE = {
  noconv: 1, div2: 0.5, div10: 0.1, div100: 0.01, div1000: 0.001, mult2: 2, mult5: 5, mult10: 10, mult100: 100
};
const TIME_MS = {
  ms: 1, milliseconds: 1, s: 1000, sec: 1000, seconds: 1000, min: 60000, minutes: 60000,
  h: 3600000, hours: 3600000, d: 86400000, days: 86400000
};
const POLL_MAX_MS = 0x7fffffff;
const NAME_MAX_BYTES = 120;
// The entity names of the base and the setup firmware, which the export is
// included into (FIRMWARE_NAMES in scripts/vitocatalog/constants.py).
const FIRMWARE_NAMES = {
  binary_sensor: ["Optolink link"],
  button: ["Restart", "Restart in safe mode", "Send finder link"],
  sensor: ["Uptime", "WiFi signal"],
  text_sensor: ["Device identification", "ESPHome version", "Finder link"]
};
// ESPHome needs these: clearing one restores the catalog's value.
const REQUIRED_KEYS = new Set(["name", "min_value", "max_value", "step"]);

const originalOf = (ent, key) => (Object.hasOwn(ent.originalProps, key) ? ent.originalProps[key] : ent.props[key]);

// Why an edited value cannot go into the export, "" when it can: ESPHome
// would refuse it, or a write could leave the range the catalog has for the
// datapoint. all: the catalog's entities, for the names.
function cellError(ent, key, text, all = []) {
  if (key === "name") {
    const name = text || (originalOf(ent, key) ?? "");
    const bytes = new TextEncoder().encode(name).length;
    if (name.includes("$")) return "ESPHome reads $ as a substitution.";
    if (bytes > NAME_MAX_BYTES) return `${bytes} bytes long, and ESPHome takes ${NAME_MAX_BYTES}.`;
    if ((FIRMWARE_NAMES[ent.component] || []).includes(name)) return `The base firmware has a ${ent.component} of this name.`;
    const twin = all.find((e) => e !== ent && e.component === ent.component && e.props.name === name);
    return twin ? `Another ${ent.component} has this name (${twin.props.id}).` : "";
  }
  if (text === (originalOf(ent, key) ?? "")) return "";
  if (key === "update_interval") {
    if (text === "" || text === "never") return "";
    const m = /^(\d*\.?\d+)\s*([a-z]+)$/.exec(text);
    const ms = m && Object.hasOwn(TIME_MS, m[2]) ? Number(m[1]) * TIME_MS[m[2]] : NaN;
    if (Number.isNaN(ms)) return "A time with its unit, such as 30s, 5min or 1h, or never.";
    return ms >= 1 && ms <= POLL_MAX_MS ? "" : "More than 0 and at most 24 days. never turns the polling off.";
  }
  if (!["min_value", "max_value", "step"].includes(key) || text === "") return "";
  if (!/^-?\d+(\.\d+)?$/.test(text)) return "A number, such as 20 or 0.5.";
  const value = Number(text);
  const scale = Number(ent.props.scale) || CONVERTER_SCALE[ent.props.converter] || 1;
  const steps = (value - (key === "step" ? 0 : Number(ent.props.value_offset) || 0)) / scale;
  if (key === "step" && value <= 0) return "More than 0.";
  if (Math.abs(steps - Math.round(steps)) > 1e-6) return `A multiple of ${scale}: the controller has no steps between.`;
  if (key === "step") return "";
  const low = Number(originalOf(ent, "min_value"));
  const high = Number(originalOf(ent, "max_value"));
  if (value < low || value > high) return `The catalog allows ${low} to ${high}.`;
  if (key === "min_value" && value > Number(ent.props.max_value)) return `Not above the maximum, ${ent.props.max_value}.`;
  if (key === "max_value" && value < Number(ent.props.min_value)) return `Not below the minimum, ${ent.props.min_value}.`;
  return "";
}

// Puts an edited value into the entity. The catalog's own value is no edit.
function editCell(ent, key, text) {
  if (!Object.hasOwn(ent.originalProps, key)) ent.originalProps[key] = ent.props[key];
  const original = ent.originalProps[key] ?? "";
  const value = text === "" && REQUIRED_KEYS.has(key) ? original : text;
  ent.props[key] = value;
  if (value === original) delete ent.modifiedProps[key]; else ent.modifiedProps[key] = value;
  return value;
}

// A selection the editor exported: the catalog it is from, or null.
function selectionSource(text) {
  const m = /^# Custom vitohome catalog export from: (\S+) \((de|en)\)$/m.exec(text.slice(0, 1000).replaceAll("\r", ""));
  return m && catalogFileOrEmpty(m[1]) ? { file: m[1], lang: m[2] } : null;
}

// What the head of an exported file says of it: the edited keys per id, the
// chip it was picked for and the lines on the setup.
function selectionHead(text) {
  const lines = text.replaceAll("\r", "").split("\n");
  const block = (start) => {
    const at = lines.findIndex((line) => start.test(line));
    const rest = at < 0 ? [] : lines.slice(at + 1);
    const end = rest.findIndex((line) => !line.startsWith("#   "));
    return at < 0 ? [] : [lines[at], ...rest.slice(0, end < 0 ? rest.length : end)];
  };
  return {
    edits: new Map(block(/^# Edited in the editor:$/).slice(1).map((line) => /^# {3}([^:]+): (.+)$/.exec(line)).filter(Boolean)
      .map(([, id, keys]) => [id, keys.split(", ")])),
    chip: (/^# Picked for burner-control chip 0x([0-9A-F]{2}) /m.exec(text) || ["", ""])[1],
    setup: block(/^# Setup[ :]/),
  };
}

// The lines of a file that another does not have in the same entity, but for its
// head, the headings and empty lines.
function missingLines(text, other) {
  const body = (yaml) => yaml.replaceAll("\r", "").replace(/^# =+\n# Custom vitohome[^]*?\n# =+\n/, "").split(/\n(?= {2}- |\w)/)
    .flatMap((block) => {
      const id = (/^ {4}id: (.+)$/m.exec(block) || ["", ""])[1].trim();
      return block.split("\n").map((line) => line.trimEnd()).filter((line) => line && !/^\s*# --- .* ---$/.test(line))
        .map((line) => ({ line, key: (/^ {2}#/.test(line) ? "" : id) + "\n" + line }));
    });
  const left = new Map();
  for (const { key } of body(other)) left.set(key, (left.get(key) || 0) + 1);
  return body(text).filter(({ key }) => {
    const n = left.get(key) || 0;
    if (n) left.set(key, n - 1);
    return !n;
  }).map(({ line }) => line);
}

// Ticks a saved selection in its catalog, with the edits its head names.
// Returns what the catalog cannot give back: the ids it does not have, and
// the lines an export would not have.
function reopenSelection(text, catalog) {
  const byId = new Map(catalog.entities.map((e) => [e.props.id, e]));
  const { edits } = selectionHead(text);
  const saved = parseCatalogYaml(text).entities;
  const gone = [];
  for (const old of saved) {
    const { id, name } = old.props;
    const ent = byId.get(id);
    if (!ent || ent.component !== old.component) {
      gone.push(id || name || `a ${old.component}`);
      continue;
    }
    ent.selected = true;
    for (const key of edits.get(id) || []) {
      const value = old.props[key];
      if (value !== undefined && !cellError(ent, key, value, catalog.entities)) editCell(ent, key, value);
    }
  }
  return { ticked: saved.length - gone.length, gone, lost: missingLines(text, buildExportYaml(catalog.entities, catalog.anchors)) };
}

// Ticks and edits for the same catalog in another language: the entity ids
// are the same in both.
function takeOver(from, to) {
  const byId = new Map(from.map((e) => [e.props.id, e]));
  for (const ent of to) {
    const old = byId.get(ent.props.id);
    if (!old) continue;
    ent.selected = old.selected;
    ent.recorded = old.recorded;
    for (const [key, value] of Object.entries(old.modifiedProps)) if (!cellError(ent, key, value, to)) editCell(ent, key, value);
  }
}

// An entity's notes as the table shows them, for picking. What a comment on a
// key of the YAML explains, or how the generator got a value, stays there and
// in the tooltip.
const PLAIN_NOTES = [
  [/^confirmed:/, "Read on a real unit."],
  [/^CAUTION: Vitosoft marks this datapoint WRITABLE/, "Read only: Vitosoft can write it, but gives no range."],
  [/^WARNING: pressing this RUNS/, "Pressing it runs a procedure on the controller at once."],
  [/^NOTE: the scale is not confirmed/, "The scale is not confirmed: the real value may be ten times smaller."],
  [/^NOTE: Vitosoft has .* here, read (like|as)/, "Scale or limits corrected: what Vitosoft gives here cannot be right."],
  [/^NOTE: Vitosoft has Sec2Hour with/, "In seconds: Vitosoft converts to hours and still says seconds."],
  [/^NOTE: read only: Vitosoft lists only/, "Read only: Vitosoft lists only 'off' as a value to write."],
  [/^NOTE: Vitosoft gives no unit here/, "Vitosoft gives no unit here: °C as for the sensor beside it."],
  [/^NOTE: conversion '\w+' has no preset/, "Not decoded: the raw number, Vitosoft's conversion for it is not known."],
  [/^NOTE: Vitosoft has (\S+) here and (\S+) .*the range both allow/, "Vitosoft gives two ranges, $1 and $2; this is what both allow."],
  [/UNVERIFIED inference/, "Read only: the scale follows from the limits and is not confirmed."],
  [/^NOTE: Vitosoft also defines this field as '([^']*)'.*hides this one when/, "On some units this is '$1' instead."],
  [/^NOTE: Vitosoft also defines this field as '([^']*)'/, "Vitosoft has the same field as '$1' too."],
  [/hides this one when/, "Vitosoft hides this one on some units."],
  [/KNOWN ISSUES/, "Operating mode: some units accept a change and do not carry it out. Try it on yours."],
  [/^Built from .*\(setpoint\)/, "Built from the setpoint and the temperature, which are taken along."],
  [/^Reads and writes the room setpoint/, "Sets the room temperature and the operating mode of this circuit."],
  [/weekly program:/, "Raw bytes: the export does not say how the program is stored."],
  [/^Fault history record/, "Raw bytes: the layout of the record is not known."],
  [/^GFA fault history/, "The texts of these faults depend on the burner-control chip."],
  [/^System fault history, slot 1 of/, "The newest fault."],
  [/^System fault history, slot (\d+) of (\d+)/, "Fault $1 of $2, the newest first."],
  [/is a sensor that is not fitted/, "Unknown while no sensor is fitted."],
  [/aligned block read: \d+ bytes/, "Such a wide read is not proven on a unit: try it first."],
  [/without a decoding/, "Raw bytes: the export has no decoding for it."],
  [/two texts name yes and no/, "Read only: Vitosoft's texts for yes and no contradict each other."]
];

function shortNotes(notes) {
  const parts = [];
  for (const line of String(notes).split("\n")) {
    if (/^(?!confirmed)[a-z_]+: /.test(line)) parts.push("");
    else if (!parts.length || !parts.at(-1) || /^([A-Z]+:|confirmed:|on\b)/.test(line)) parts.push(line.trim());
    else parts[parts.length - 1] += " " + line.trim();
  }
  const shown = parts.filter(Boolean).map((part) => {
    const states = /^on(?: \S+)? = (.+); off(?: \S+)? = (.+?)(?: \(field values\))?$/.exec(part);
    if (states) return `On is "${states[1].replace(/^\d+: /, "")}", off is "${states[2].replace(/^\d+: /, "")}".`;
    for (const [pattern, text] of PLAIN_NOTES) {
      const m = pattern.exec(part);
      if (m) return text.replace(/\$(\d)/g, (_all, n) => m[n]);
    }
    const text = part.replace(/^NOTE: /, "").replaceAll("`", "");
    if (/\w_\w|0x|->|\braw\b|noconv|\b(div|mult)\d|--|getError|read-modify-write|^export factor|^stored as/.test(text)) return "";
    return text.length > 150 ? text.slice(0, text.lastIndexOf(" ", 150)) + " …" : text;
  });
  return [...new Set(shown.filter(Boolean))].join("\n");
}

// The first entities to tick, none of which writes: what Vitosoft's overview of
// the unit reads. A unit without one gets its measured temperatures and the
// burner's states instead.
const hasOverview = (shown) => shown.some((e) => (e.tags || []).includes("overview") && !writes(e));
function starterSet(shown) {
  if (hasOverview(shown)) return shown.filter((e) => (e.tags || []).includes("overview") && !writes(e));
  const measured = ({ component, props }) => component === "sensor" && props.device_class === "temperature" &&
    !/^\(|\b(set|max|min|limit|input|eingang)|soll|maxim|minim|grenzwert|differen|cancel|abbruch/i.test(props.name);
  const burning = ({ component, props }) => component === "binary_sensor" && /^(status )?(burner|brenner)( ?(flame|flamme))?$|^flamm?e?n? ?signal$/i.test(props.name);
  const set = shown.filter((e) => measured(e) || burning(e));
  return set.some(measured) ? set : [];
}

const isCompanion = (file) => /^gfa\/chip_\w+\.yaml$/.test(file || "");

// Where the export of a catalog goes below catalogs/, and its key under
// packages:. A companion with fault texts keeps its place and has a key of its
// own: it extends entities of the unit's selection.
function exportPlace(file) {
  if (isCompanion(file)) return { key: "gfa", path: file };
  return { key: "catalog", path: (file || "catalog.yaml").replace(/(_selected)?\.ya?ml$/i, "").replace(/\//g, "_") + "_selected.yaml" };
}

// "!extend gfa_fehler_01" -> "gfa_fehler_01": the entity a companion adds to.
const extendedId = (ent) => (/^!extend (\w+)$/.exec(ent.props.id || "") || [])[1] || "";

function initEditorUI() {
  const $ = (id) => document.getElementById(id);

  let columns = [...BASE_COLUMNS];
  let activeColumns = [];
  let entities = [];
  let filteredEntities = [];
  let anchorRegistry = {};
  let resolveData = null;
  let currentFile = "";
  let currentLang = "de";
  let currentGfa = "";
  let localFile = false;
  let reopening = null; // a saved selection's text while its catalog loads
  let opened = null; // what to say of the file opened last: { text, action }
  let savedSetup = []; // the setup lines of the file opened, for its next export
  let askedToken = ""; // the finder's: several types can share a file
  let askedTicks = new Set(); // the fault slots ticked in the unit's catalog
  // What the table shows, for a load that fails: { file, lang, local, label }.
  let loaded = null;
  let unsaved = false; // ticks or edits since the last export
  let undoTicks = null; // the entities ticked before the last bulk change
  let loadSeq = 0;
  let sortCol = null;
  let sortAsc = true;
  let lastCheckedIndex = null;
  let columnFilters = {};
  let activeTags = new Set(); // tag chips switched on: an entity must carry all of them
  // Setup (setup.js): the link's identification and probe values, the
  // catalog's rules, values set by hand, and what they hide.
  const ident = { id: "", hw: "", sw: "", f0: "", panel: "", pl: "", pv: "" };
  let probesData = null;
  let setupSidecar = null;
  const setupOverrides = {};
  let setupResult = null;

  function initParams() {
    const params = new URLSearchParams(location.search);
    const askedLang = langOrNull(params.get("lang"));
    if (askedLang) {
      currentLang = askedLang;
    } else {
      try {
        currentLang = langOrNull(localStorage.getItem("vitohome-lang")) || currentLang;
      } catch { /* ignore */ }
    }
    $("lang-select").value = currentLang;
    currentFile = catalogFileOrEmpty(params.get("file"));
    askedToken = params.get("token") || "";
    askedTicks = new Set((params.get("tick") || "").split(",").filter(Boolean));
    currentGfa = (params.get("gfa") || "").toUpperCase();
    for (const key of Object.keys(ident)) ident[key] = (params.get(key) || "").trim();
    // Back to the finder with the unit's identification; finder=1 keeps it
    // from forwarding here again.
    if (ident.id) {
      const back = new URLSearchParams({ lang: currentLang, finder: "1" });
      for (const key of ["id", "hw", "sw", "f0", "gfa", "panel", "pl", "pv"]) if (params.get(key)) back.set(key, params.get(key));
      $("finder-link").href = "index.html?" + back.toString();
    }
    // set=tech:value;tech:value -- facts set by hand ("" forces unknown).
    for (const pair of (params.get("set") || "").split(";")) {
      const at = pair.lastIndexOf(":");
      if (at > 0) setupOverrides[pair.slice(0, at)] = pair.slice(at + 1);
    }
  }

  async function loadProbesJson() {
    for (const url of ["probes.json", "../example/catalogs/probes.json", RAW_BASE + "probes.json"]) {
      try {
        const r = await fetch(url);
        if (r.ok) {
          probesData = await r.json();
          computeSetup();
          return;
        }
      } catch { /* try next */ }
    }
  }

  // The catalog's <stem>.setup.json, when Vitosoft's rules touch it.
  async function fetchSidecar(seq) {
    setupSidecar = null;
    const token = resolveData && Object.values(resolveData.tokens || {}).find((t) => t.file === currentFile);
    if (localFile || !currentFile.endsWith(".yaml") || (resolveData && !(token && token.setup))) {
      computeSetup();
      return;
    }
    const path = catalogPath(currentLang, currentFile.replace(/\.yaml$/, ".setup.json"));
    for (const url of [`catalogs/${path}`, `../example/catalogs/${path}`, RAW_BASE + path]) {
      try {
        const r = await fetch(url);
        if (r.ok) {
          const data = await r.json();
          if (seq !== loadSeq) return;
          if (data.schema !== 2) continue;
          setupSidecar = data;
          break;
        }
      } catch { /* try next */ }
    }
    computeSetup();
  }

  function probeList() {
    return probesData && ident.pl ? (probesData.lists || {})[ident.pl] || null : null;
  }

  // Evaluate the rules and mark each entity: ent.setupHidden holds the reasons.
  function computeSetup() {
    const list = probeList();
    const values = list && ident.pv ? decodeProbeValues(list.reads, ident.pv) : null;
    setupResult = setupSidecar ? evaluateSetup(setupSidecar, values || {}, currentGfa || null, setupOverrides) : null;
    for (const ent of entities) {
      const id = ent.props.id;
      ent.setupHidden = setupResult && id ? setupResult.hidden.get(id) || null : null;
    }
    // A composite (water_heater, climate) goes with the entities it is built
    // from: hidden when one of them is.
    const byId = new Map(entities.filter((e) => e.props.id).map((e) => [e.props.id, e]));
    for (const ent of entities) {
      if (ent.setupHidden || !COMPOSITE_DOMAINS.has(ent.component)) continue;
      const parts = new Set();
      for (const line of [...ent.preComments, ...ent.rawLines]) {
        for (const m of line.matchAll(/[A-Za-z][A-Za-z0-9_]+/g)) if (m[0] !== ent.props.id && byId.has(m[0])) parts.add(m[0]);
      }
      const hiddenPart = [...parts].find((p) => byId.get(p).setupHidden);
      if (hiddenPart) ent.setupHidden = [`built from ${hiddenPart}: ${byId.get(hiddenPart).setupHidden.join("; ")}`];
    }
    for (const ent of entities) {
      if (ent.setupHidden) ent.props._setup = ent.setupHidden.join("\n"); else delete ent.props._setup;
    }
    renderSetupPanel(list, values);
    if (entities.length) {
      computeActiveColumns();
      buildTableHeader();
      refreshTableBody();
      fitTable();
    }
  }

  function setupApplied() {
    return Boolean(setupResult) && $("setup-apply").checked;
  }

  function writeOverridesToUrl() {
    const url = new URL(location.href);
    const text = Object.entries(setupOverrides).map(([k, v]) => `${k}:${v}`).join(";");
    if (text) url.searchParams.set("set", text); else url.searchParams.delete("set");
    history.replaceState(null, "", url);
  }

  function renderSetupPanel(list, values) {
    const panel = $("setup-panel");
    const hasIdent = Boolean(ident.id || ident.pl);
    panel.classList.toggle("hidden", !setupSidecar && !hasIdent);
    const device = [];
    if (ident.id) {
      device.push(`Device 0x${ident.id}` + (ident.hw ? ` HW 0x${ident.hw}` : "") + (ident.sw ? ` SW 0x${ident.sw}` : "") +
        (ident.f0 ? ` F0 ${ident.f0}` : "") + (ident.panel ? ` panel ${ident.panel}` : ""));
      const listing = resolveData && resolveData.devices && resolveData.devices[ident.id.toUpperCase()];
      if (listing) {
        const confirmed = listing.confirmed || [];
        device.push("protocol " + listing.protocols.map((p) => p + (confirmed.includes(p) ? " (confirmed)" : "")).join(", then "));
      }
    }
    if (currentGfa) device.push(`burner control 0x${currentGfa}`);
    if (ident.pl) {
      if (!list) {
        device.push(`probe list ${ident.pl}: not in probes.json${probesData ? "" : " (not loaded)"}`);
      } else if (!values) {
        device.push(`probe list ${ident.pl}: the values in the link do not fit it`);
      } else {
        const count = { answered: 0, refused: 0, silent: 0 };
        for (const v of Object.values(values)) count[v.outcome] += 1;
        device.push(`probe list ${ident.pl}: ${list.reads.length} reads, ${count.answered} answered, ` +
          `${count.refused} refused, ${count.silent} without answer`);
      }
    } else if (setupSidecar) {
      device.push("nothing read from the unit yet: set what you know below, or flash the setup firmware from the finder");
    }
    $("setup-device").textContent = device.join(" · ");

    const tbody = $("setup-table");
    tbody.replaceChildren();
    if (!setupResult) {
      $("setup-summary").textContent = setupSidecar === null && currentFile ? "Vitosoft has no display rules for this catalog." : "";
      $("setup-fact-count").textContent = "0";
      return;
    }
    const hiddenCount = setupResult.hidden.size;
    $("setup-summary").textContent = `${hiddenCount} entit${hiddenCount === 1 ? "y" : "ies"} hidden by this setup` +
      (setupResult.open ? `, ${setupResult.open} more depend on settings not read or set yet` : "");
    const settings = settingsOf(setupResult.facts);
    $("setup-fact-count").textContent = String(settings.length);
    for (const { techs, name: label, names, info, options } of settings) {
      const tr = document.createElement("tr");
      const name = document.createElement("td");
      name.textContent = label;
      name.title = `${names.join(" / ")} · ${info.fact.probe}`;
      const read = document.createElement("td");
      read.className = "mono";
      read.textContent = info.raw ? info.raw.map((b) => b.toString(16).toUpperCase().padStart(2, "0")).join(" ") :
        info.source === "gfa" ? `0x${currentGfa} (link)` : "—";
      const outcome = document.createElement("td");
      const kind = info.outcome === "answered" ? (info.plausible === false ? "implausible" : "answered") : info.outcome;
      outcome.append(createBadge(kind === "answered" ? "ok" : kind === "unread" ? "muted-badge" : "warn", kind));
      const used = document.createElement("td");
      const fact = { ...info.fact, options };
      used.textContent = factLabel(fact, info.value) + (info.source ? ` · ${info.source}` : "");
      const set = document.createElement("td");
      const sel = document.createElement("select");
      sel.setAttribute("aria-label", label);
      // "unknown" takes back a value that was read; without one it is the same.
      const unread = info.outcome === "unread";
      sel.append(new Option(unread ? "not set" : "as read", "auto"), ...(unread ? [] : [new Option("unknown", "")]));
      for (const v of Object.keys(options)) sel.append(new Option(factLabel(fact, Number(v)), v));
      const byHand = techs.find((tech) => Object.hasOwn(setupOverrides, tech));
      const chosen = byHand ? setupOverrides[byHand] : "auto";
      if (![...sel.options].some((option) => option.value === chosen)) sel.append(new Option(chosen || "unknown", chosen));
      sel.value = chosen;
      sel.addEventListener("change", () => {
        for (const tech of techs) delete setupOverrides[tech];
        if (sel.value !== "auto") setupOverrides[techs[0]] = sel.value;
        writeOverridesToUrl();
        computeSetup();
      });
      set.append(sel);
      tr.append(name, read, outcome, used, set);
      tbody.append(tr);
    }
  }

  // Every filter in effect, each a chip that removes it.
  function renderActiveFilters() {
    const box = $("active-filters");
    box.replaceChildren();
    const chips = [];
    const add = (text, title, clear) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "filter-chip";
      chip.textContent = text;
      chip.title = title;
      chip.addEventListener("click", clear);
      chips.push(chip);
    };
    if (setupApplied() && setupResult.hidden.size) {
      add(`Setup: ${setupResult.hidden.size} hidden`, "Entities Vitosoft hides for this setup; click to show them",
        () => { $("setup-apply").checked = false; refreshTableBody(); });
    }
    const chip = activeGfaChip();
    if (chip) {
      add(`Burner control 0x${chip}`, "Burner-control datapoints listed for other chips only are hidden",
        () => { $("gfa-chip-select").value = ""; $("gfa-chip-select").dispatchEvent(new Event("change")); });
    }
    for (const tag of activeTags) {
      add(`Tag: ${TAG_LABELS[tag] || tag}`, "Only entities with this Vitosoft tag", () => {
        activeTags.delete(tag);
        buildTagChips();
        refreshTableBody();
      });
    }
    const search = $("global-search").value.trim();
    if (search) add(`Search: ${search}`, "Global search", () => { $("global-search").value = ""; refreshTableBody(); });
    for (const [key, value] of Object.entries(columnFilters)) {
      if (key === "_selected") {
        if (value && value !== "all") {
          add(`Selection: ${value}`, "Selection filter", () => { columnFilters._selected = "all"; buildTableHeader(); refreshTableBody(); });
        }
        continue;
      }
      if (!value || !value.trim()) continue;
      const col = columns.find((c) => c.key === key);
      add(`${col ? col.label : key}: ${value.trim()}`, "Column filter", () => {
        delete columnFilters[key];
        buildTableHeader();
        refreshTableBody();
      });
    }
    box.classList.toggle("hidden", chips.length === 0);
    if (!chips.length) return;
    const caption = document.createElement("span");
    caption.className = "caption";
    caption.textContent = `Filters in effect (${filteredEntities.length} of ${entities.length} shown):`;
    box.append(caption, ...chips);
  }

  async function loadResolveJson() {
    for (const url of ["resolve.json", "../example/catalogs/resolve.json", RAW_BASE + "resolve.json"]) {
      try {
        const r = await fetch(url);
        if (r.ok) {
          resolveData = await r.json();
          populateCatalogDropdown();
          showTitle();
          if (entities.length && !setupSidecar) fetchSidecar(loadSeq);
          if (entities.length) buildGfaChipSelect(); // the chip names arrived after the catalog
          updateGfaBanner();
          return;
        }
      } catch { /* try next */ }
    }
  }

  const LANG_NAMES = { de: "German", en: "English" };

  // The catalog shown, as a unit: "Vitodens 3xx-W/F, ... · VScotHO1_72 ·
  // English". Before resolve.json is here, and for other files, the label.
  function showTitle() {
    if (!loaded) return;
    const tokens = Object.entries((resolveData && resolveData.tokens) || {}).filter(([, t]) => t.file === loaded.file);
    const [token, info] = tokens.find(([t]) => t === askedToken) || tokens[0] || [];
    const chip = /^gfa\/chip_(\w+)\.yaml$/.exec(loaded.file);
    if (!loaded.local && token) loaded.name = [catalogName(token, info), token, LANG_NAMES[loaded.lang]].filter(Boolean).join(" · ");
    else if (!loaded.local && chip) loaded.name = `Fault texts for burner-control chip 0x${chip[1]} · ${LANG_NAMES[loaded.lang]}`;
    else loaded.name = loaded.label;
    $("catalog-title").textContent = loaded.name;
    $("catalog-title").title = loaded.label;
    document.title = `${loaded.name} — vitohome catalog editor`;
  }

  function populateCatalogDropdown() {
    if (!resolveData || !resolveData.tokens) return;
    const sel = $("catalog-select");
    sel.replaceChildren(new Option("— Select catalog —", ""));

    // By product name, one group per family; the token tells revisions apart.
    const groups = new Map();
    const seenFiles = new Set();
    const entries = Object.entries(resolveData.tokens)
      .filter(([, info]) => info.status === "ok" && info.file)
      .map(([token, info]) => ({ token, info, units: catalogName(token, info) }))
      .sort((a, b) => a.units.localeCompare(b.units) || a.token.localeCompare(b.token));
    for (const { token, info, units } of entries) {
      if (seenFiles.has(info.file)) continue;
      seenFiles.add(info.file);
      const family = /^Vito[a-z]+/.exec(units);
      const group = family ? family[0] : token.startsWith("GWG") ? "Gas wall units (GWG)" : "Other";
      const opt = new Option(units ? `${units} · ${token}` : token, info.file);
      if (info.product) opt.title = info.product;
      groups.set(group, [...(groups.get(group) || []), opt]);
    }
    for (const [label, options] of [...groups].sort(([a], [b]) => (a === "Other") - (b === "Other") || a.localeCompare(b))) {
      const group = document.createElement("optgroup");
      group.label = label;
      group.append(...options);
      sel.append(group);
    }

    if (resolveData.gfa_chips) {
      const gfaGroup = document.createElement("optgroup");
      gfaGroup.label = "GFA Burner-Control Companions";
      for (const [chip, name] of Object.entries(resolveData.gfa_chips).sort((a, b) => a[0].localeCompare(b[0]))) {
        const file = `gfa/chip_${chip}.yaml`;
        const opt = new Option(`GFA 0x${chip} — ${name} (${file})`, file);
        gfaGroup.append(opt);
      }
      sel.append(gfaGroup);
    }

    if (currentFile) sel.value = currentFile;
  }

  function updateGfaBanner() {
    const link = $("gfa-companion-link");
    link.classList.add("hidden");
    $("gfa-companion-ask").classList.add("hidden");
    if (!resolveData || !resolveData.tokens || !currentFile || localFile) return;

    const matchingToken = Object.values(resolveData.tokens).find((t) => t.file === currentFile);
    if (!matchingToken || !matchingToken.gfa) return;

    const chips = resolveData.gfa_chips || {};
    if (currentGfa && chips[currentGfa]) {
      const gfaFile = `gfa/chip_${currentGfa}.yaml`;
      link.textContent = `Fault texts for chip 0x${currentGfa} (${chips[currentGfa]}) →`;
      // The faults ticked here are ticked there: the two files go together.
      const slots = gfaSlots();
      link.href = `editor.html?lang=${encodeURIComponent(currentLang)}&file=${encodeURIComponent(gfaFile)}` +
        (slots.length ? `&tick=${slots.join(",")}` : "");
      link.classList.remove("hidden");
      return;
    }
    const pick = $("gfa-companion-pick");
    pick.replaceChildren(new Option("not set", ""));
    for (const chip of Object.keys(chips).sort()) pick.append(new Option(`0x${chip} — ${chips[chip]}`, chip));
    $("gfa-companion-ask").classList.remove("hidden");
    $("gfa-chip-label").classList.add("hidden"); // one question at a time
  }

  function discoverColumns(parsedEntities) {
    const knownKeys = new Set(BASE_COLUMNS.map((c) => c.key));
    knownKeys.add("platform");
    const dynamicCols = [];
    for (const ent of parsedEntities) {
      for (const k of Object.keys(ent.props)) {
        if (!knownKeys.has(k)) {
          knownKeys.add(k);
          dynamicCols.push({ key: k, label: k, mono: true });
        }
      }
    }
    columns = [...BASE_COLUMNS, ...dynamicCols];
  }

  function computeActiveColumns() {
    const showEmpty = $("show-empty-cols").checked;
    if (showEmpty) {
      activeColumns = [...columns];
    } else {
      activeColumns = columns.filter((col) => col.key === "name" ||
        entities.some((e) => e.props[col.key] !== undefined && e.props[col.key] !== "")
      );
    }
  }

  function parseSortableValue(val, col) {
    if (val === undefined || val === null || val === "") return null;
    if (col.numericHex) {
      const n = parseInt(String(val), 16);
      return Number.isNaN(n) ? String(val).toLowerCase() : n;
    }
    if (col.interval) {
      const m = /^(\d+(?:\.\d+)?)\s*(ms|s|min|h)?$/i.exec(String(val).trim());
      if (m) {
        const num = parseFloat(m[1]);
        const unit = (m[2] || "s").toLowerCase();
        const mult = unit === "ms" ? 0.001 : unit === "min" ? 60 : unit === "h" ? 3600 : 1;
        return num * mult;
      }
    }
    if (col.numeric) {
      const n = parseFloat(String(val));
      return Number.isNaN(n) ? String(val).toLowerCase() : n;
    }
    return String(val).toLowerCase();
  }

  function matchesColumnFilter(cellVal, filterRaw) {
    const f = filterRaw.trim();
    if (!f) return true;
    const str = String(cellVal ?? "").toLowerCase();
    if (f === "*") return str.length > 0;
    if (f === "!" || f.toLowerCase() === "empty") return str.length === 0;
    if (f.startsWith("!") && f.length > 1) {
      return !str.includes(f.slice(1).trim().toLowerCase());
    }
    if (f.startsWith("=") && f.length > 1) {
      return str === f.slice(1).trim().toLowerCase();
    }
    return str.includes(f.toLowerCase());
  }

  function applyFiltersAndSort() {
    const globalQuery = $("global-search").value.trim().toLowerCase();
    const globalTerms = globalQuery ? globalQuery.split(/\s+/) : [];
    const selFilter = columnFilters._selected || "all";

    filteredEntities = entities.filter((ent) => {
      if (selFilter === "selected" && !ent.selected) return false;
      if (selFilter === "unselected" && ent.selected) return false;
      for (const tag of activeTags) {
        if (!(ent.tags || []).includes(tag)) return false;
      }
      if (!matchesGfaChip(ent, activeGfaChip())) return false;
      if (setupApplied() && ent.setupHidden) return false;

      for (const col of activeColumns) {
        const cf = columnFilters[col.key];
        if (cf && !matchesColumnFilter(ent.props[col.key], cf)) {
          return false;
        }
      }

      if (globalTerms.length > 0) {
        const hay = activeColumns.map((c) => ent.props[c.key] || "").join(" ").toLowerCase();
        for (const term of globalTerms) {
          if (!hay.includes(term)) return false;
        }
      }
      return true;
    });

    if (sortCol) {
      const colDef = activeColumns.find((c) => c.key === sortCol);
      if (colDef) {
        filteredEntities.sort((a, b) => {
          const va = parseSortableValue(a.props[sortCol], colDef);
          const vb = parseSortableValue(b.props[sortCol], colDef);
          if (va === null && vb === null) return a.index - b.index;
          if (va === null) return 1;
          if (vb === null) return -1;
          if (va < vb) return sortAsc ? -1 : 1;
          if (va > vb) return sortAsc ? 1 : -1;
          return a.index - b.index;
        });
      }
    } else {
      filteredEntities.sort((a, b) => a.index - b.index);
    }
  }

  function buildTableHeader() {
    const headRow = $("header-row");
    const filterRow = $("filter-row");
    headRow.replaceChildren();
    filterRow.replaceChildren();

    const thCheck = document.createElement("th");
    thCheck.className = "sticky-col";
    const masterCb = document.createElement("input");
    masterCb.type = "checkbox";
    masterCb.id = "master-checkbox";
    masterCb.title = "Select / deselect all visible rows";
    masterCb.setAttribute("aria-label", masterCb.title);
    masterCb.addEventListener("change", () => bulkTick(filteredEntities, masterCb.checked));
    thCheck.append(masterCb);
    headRow.append(thCheck);

    const thCheckFilter = document.createElement("th");
    thCheckFilter.className = "sticky-col";
    const selSelect = document.createElement("select");
    selSelect.className = "col-filter";
    selSelect.style.minWidth = "3.4rem";
    selSelect.title = "Filter by selection state";
    selSelect.setAttribute("aria-label", selSelect.title);
    for (const [val, text] of [["all", "All"], ["selected", "✓"], ["unselected", "☐"]]) {
      const opt = document.createElement("option");
      opt.value = val;
      opt.textContent = text;
      selSelect.append(opt);
    }
    selSelect.value = columnFilters._selected || "all";
    selSelect.addEventListener("change", () => {
      columnFilters._selected = selSelect.value;
      refreshTableBody();
    });
    thCheckFilter.append(selSelect);
    filterRow.append(thCheckFilter);

    for (const col of activeColumns) {
      const th = document.createElement("th");
      th.dataset.key = col.key;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "sort-btn";
      const labelSpan = document.createElement("span");
      labelSpan.textContent = col.label;
      const indSpan = document.createElement("span");
      indSpan.className = "sort-ind";
      indSpan.textContent = sortCol === col.key ? (sortAsc ? "▲" : "▼") : "";
      btn.append(labelSpan, indSpan);
      btn.addEventListener("click", () => {
        if (sortCol === col.key) {
          if (!sortAsc) { sortCol = null; sortAsc = true; }
          else { sortAsc = false; }
        } else {
          sortCol = col.key;
          sortAsc = true;
        }
        buildTableHeader();
        refreshTableBody();
      });
      th.append(btn);
      headRow.append(th);

      const fth = document.createElement("th");
      fth.dataset.key = col.key;
      const input = document.createElement("input");
      input.type = "search";
      input.className = "col-filter";
      // The column's content sets its width, not the input's default size.
      input.size = 1;
      input.placeholder = "Filter…";
      input.setAttribute("aria-label", `Filter ${col.label}`);
      input.title = "Substring match, =exact, !exclude, * (non-empty), empty";
      input.value = columnFilters[col.key] || "";

      if (!col.isMap && col.key !== "_notes" && col.key !== "name" && col.key !== "id") {
        const uniqueVals = [...new Set(entities.map((e) => e.props[col.key]).filter((v) => v !== undefined && v !== ""))];
        if (uniqueVals.length > 0 && uniqueVals.length <= 80) {
          const listId = "dl-" + col.key;
          input.setAttribute("list", listId);
          const dl = document.createElement("datalist");
          dl.id = listId;
          for (const u of uniqueVals.sort()) {
            const opt = document.createElement("option");
            opt.value = u;
            dl.append(opt);
          }
          fth.append(dl);
        }
      }

      input.addEventListener("input", () => {
        columnFilters[col.key] = input.value;
        refreshSoon();
      });
      fth.append(input);
      filterRow.append(fth);
    }
  }

  function createBadge(cls, text) {
    const b = document.createElement("span");
    b.className = "badge " + cls;
    b.textContent = text;
    return b;
  }

  const NAME_COLS = 34;

  function renderCellContent(ent, col) {
    const val = ent.props[col.key];
    if (col.editable && (val !== undefined || col.key === "update_interval")) {
      // A name can wrap on a narrow screen, which an input cannot.
      const inp = document.createElement(col.key === "name" ? "textarea" : "input");
      const modified = () => ent.modifiedProps[col.key] !== undefined;
      inp.className = `cell-edit${modified() ? " modified" : ""}`;
      inp.value = val ?? "";
      // Wide enough for the value; a long name wraps instead of being cut.
      const width = Math.max(4, inp.value.length + 1);
      if (col.key === "name") {
        inp.cols = Math.min(width, NAME_COLS);
        inp.rows = Math.ceil(width / NAME_COLS);
      } else {
        inp.type = "text";
        inp.size = width;
      }
      inp.placeholder = "—";
      inp.setAttribute("aria-label", `${col.label} of ${ent.props.name || ent.props.id}`);
      const error = document.createElement("div");
      error.className = "cell-error";
      error.setAttribute("role", "alert");
      inp.addEventListener("keydown", (ev) => {
        if (ev.key !== "Enter") return;
        ev.preventDefault();
        inp.blur();
      });
      inp.addEventListener("change", () => {
        // ESPHome keeps "/" for the entity's address: the catalogs have "⁄".
        const typed = inp.value.replace(/\s+/g, " ").trim();
        const text = col.key === "name" ? typed.replaceAll("/", "\u2044") : typed;
        error.textContent = cellError(ent, col.key, text, entities);
        inp.setAttribute("aria-invalid", error.textContent ? "true" : "false");
        if (error.textContent) {
          error.textContent += ` Not taken over: ${ent.props[col.key] || "the hub's default"} stays.`;
          return;
        }
        inp.value = editCell(ent, col.key, text);
        inp.classList.toggle("modified", modified());
        if (col.key === "name") nameText.textContent = inp.value;
        changed();
      });
      const box = document.createDocumentFragment();
      box.append(inp, error);
      if (col.key !== "name") return box;
      // The list shows the name as text, for a tap on the row ticks it; the
      // pencil opens the field.
      const nameText = document.createElement("span");
      nameText.className = "name-text";
      nameText.textContent = inp.value;
      const pencil = document.createElement("button");
      pencil.type = "button";
      pencil.className = "rename";
      pencil.textContent = "✎";
      pencil.setAttribute("aria-label", `Rename ${inp.value}`);
      pencil.addEventListener("click", () => {
        inp.parentElement.classList.add("renaming");
        inp.focus();
      });
      inp.addEventListener("blur", () => {
        if (inp.getAttribute("aria-invalid") !== "true") inp.parentElement.classList.remove("renaming");
      });
      box.prepend(nameText, pencil);
      return box;
    }

    if (col.key === "name" && !val) {
      const id = document.createElement("span");
      id.className = "name-text entity-id";
      id.textContent = extendedId(ent) || ent.props.id || "";
      return id;
    }
    if (val === undefined || val === "") return "";

    if (col.key === "component") {
      if (!writes(ent)) return createBadge("muted-badge", val);
      const badge = createBadge("warn", `${val} · writes`);
      badge.title = "Home Assistant can change this setting in the controller";
      return badge;
    }
    if (col.key === "disabled_by_default") {
      if (isActionEntity(ent)) {
        const kept = createBadge("ok", val + " (kept on export)");
        kept.title = "An action button stays disabled by default: pressing it runs a procedure on the controller";
        return kept;
      }
      const span = document.createElement("span");
      span.className = "badge warn";
      span.title = "Will be omitted when exported so the entity is enabled by default";
      span.textContent = val + " (omitted on export)";
      return span;
    }
    if (col.key === "access" && val === "gfa") {
      const badge = createBadge("warn", "gfa · burner control");
      badge.title = "Read in the burner control's own address space (0x6B; Vitosoft GFA_READ). " +
        "Needs protocol KW or P300. " +
        (ent.gfaChips.length ? `Listed for chip(s) 0x${ent.gfaChips.join(", 0x")}.` : "Listed for no particular chip.");
      return badge;
    }
    if (col.key === "type" && isActionEntity(ent)) {
      const badge = createBadge("stop", "action · runs a procedure");
      badge.title = "Pressing this button RUNS a procedure on the controller (Vitosoft Remote_Procedure_Call), " +
        "at once and without asking. Some clear a history, some reset settings or codings.";
      return badge;
    }
    if (col.isMap) {
      const lines = String(val).split("\n");
      if (lines.length <= 2) {
        const div = document.createElement("div");
        div.className = "note-text";
        div.style.fontFamily = "var(--mono)";
        div.textContent = val;
        return div;
      }
      const details = document.createElement("details");
      details.className = "map-details";
      const summary = document.createElement("summary");
      summary.textContent = lines[0].startsWith("*")
        ? lines[0]
        : `${lines.length} items (${lines[0].slice(0, 28)}…)`;
      const pre = document.createElement("div");
      pre.className = "map-list";
      pre.textContent = val;
      details.append(summary, pre);
      return details;
    }
    if (col.key === "_setup") {
      const div = document.createElement("div");
      div.className = "note-text";
      div.textContent = val;
      div.title = "Vitosoft hides this entity while this holds";
      return div;
    }
    if (col.key === "_notes") {
      const div = document.createElement("div");
      div.className = "note-text";
      div.textContent = shortNotes(val);
      div.title = val;
      return div;
    }
    return document.createTextNode(val);
  }

  // Rows are built a screenful at a time, more as the last one comes into
  // view: a full table of 2300 rows takes the browser a second per change.
  // The list instead of the table: the same condition as in editor.html.
  const smallWindow = window.matchMedia("(max-width: 48rem), (max-height: 34rem)");
  const isList = () => smallWindow.matches && !$("catalog-table").classList.contains("as-table");

  const CHUNK = 150;
  let rendered = 0;
  const rowOf = new Map(); // entity -> { tr, cb }
  const moreRows = new IntersectionObserver((seen) => {
    if (seen.some((entry) => entry.isIntersecting)) appendRows();
  });

  function messageRow(text, className) {
    const tr = document.createElement("tr");
    tr.className = className;
    const td = document.createElement("td");
    td.colSpan = activeColumns.length + 1;
    td.textContent = text;
    tr.append(td);
    return tr;
  }

  function buildRow(ent, visibleIdx) {
    const tr = document.createElement("tr");
    tr.classList.toggle("selected", ent.selected);
    tr.classList.toggle("writes", writes(ent));
    tr.classList.toggle("undecoded", /has no preset/.test(ent.props._notes || ""));
    const tdCheck = document.createElement("td");
    tdCheck.className = "sticky-col";
    const label = document.createElement("label");
    label.className = "row-tick";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = ent.selected;
    cb.setAttribute("aria-label", `Select ${ent.props.name || ent.props.id}`);
    cb.addEventListener("click", (ev) => {
      const from = ev.shiftKey && lastCheckedIndex !== null ? lastCheckedIndex : visibleIdx;
      lastCheckedIndex = visibleIdx;
      if (from === visibleIdx) tick([ent], cb.checked);
      else bulkTick(filteredEntities.slice(Math.min(from, visibleIdx), Math.max(from, visibleIdx) + 1), cb.checked);
    });
    tr.addEventListener("click", (ev) => {
      if (isList() && !ev.target.closest("button, textarea, input, label")) cb.click();
    });
    label.append(cb);
    tdCheck.append(label);
    tr.append(tdCheck);
    for (const col of activeColumns) {
      const td = document.createElement("td");
      if (col.mono) td.className = "mono";
      td.dataset.key = col.key;
      td.append(renderCellContent(ent, col));
      tr.append(td);
    }
    rowOf.set(ent, { tr, cb });
    return tr;
  }

  function appendRows() {
    const tbody = $("table-body");
    const more = tbody.querySelector(".more-row");
    if (more) more.remove();
    const rows = filteredEntities.slice(rendered, rendered + CHUNK).map((ent, i) => buildRow(ent, rendered + i));
    rendered += rows.length;
    tbody.append(...rows);
    moreRows.disconnect();
    if (rendered < filteredEntities.length) {
      const next = messageRow(`${filteredEntities.length - rendered} more…`, "more-row");
      tbody.append(next);
      moreRows.observe(next);
    }
  }

  function renderRows() {
    $("table-body").replaceChildren();
    $("table-container").scrollTop = 0;
    rowOf.clear();
    rendered = 0;
    if (!filteredEntities.length) $("table-body").append(messageRow("No datapoint matches the filters.", "message-row"));
    appendRows();
  }

  // Ticks or unticks entities, in the rows there are.
  function setTicks(ents, on) {
    for (const ent of ents) {
      ent.selected = on;
      const row = rowOf.get(ent);
      if (!row) continue;
      row.cb.checked = on;
      row.tr.classList.toggle("selected", on);
    }
  }

  // The texts above the list change with the ticks; the rows stay where they
  // are under the finger.
  function ticksChanged() {
    const top = () => $("table-container").getBoundingClientRect().top;
    const before = top();
    changed();
    updateCounters();
    const moved = top() - before;
    if (moved && isList()) window.scrollBy(0, moved);
  }

  function tick(ents, on) {
    undoTicks = null;
    setTicks(ents, on);
    ticksChanged();
  }

  // Many at once, with a way back.
  function bulkTick(ents, on) {
    const before = entities.filter((e) => e.selected);
    setTicks(ents, on);
    undoTicks = before;
    ticksChanged();
  }

  function undoBulkTick() {
    const before = undoTicks;
    undoTicks = null;
    setTicks(entities, false);
    setTicks(before, true);
    ticksChanged();
  }

  const count = (n) => `${n} datapoint${n === 1 ? "" : "s"}`;
  const isEdited = (e) => Object.keys(e.modifiedProps).length > 0;

  function changed() {
    unsaved = entities.some((e) => e.selected || isEdited(e));
    updateGfaBanner();
    showGuide();
  }

  // Before ticks and edits go: whether they may.
  function mayDrop() {
    if (!unsaved) return true;
    const ticked = entities.filter((e) => e.selected).length;
    const edited = entities.filter(isEdited).length;
    const done = [ticked && `ticked ${count(ticked)}`, edited && `edited ${count(edited)}`].filter(Boolean).join(" and ");
    return window.confirm(`You have ${done} and not exported since. Drop that?`);
  }

  function updateCounters() {
    const total = entities.length;
    const shown = filteredEntities.length;
    const selected = entities.filter((e) => e.selected);
    const selCount = selected.length;
    const writeCount = selected.filter(writes).length;

    $("stats-badge").textContent = `${shown} / ${total} shown`;
    $("selected-badge").textContent = `${selCount} selected` + (writeCount ? `, ${writeCount} write` : "");
    $("selected-badge").className = `badge ${writeCount ? "warn" : "ok"}`;

    // The buttons for "these" need a search or a filter that says which.
    const narrowed = isNarrowed();
    const shownTicked = filteredEntities.filter((e) => e.selected).length;
    $("select-filtered-btn").classList.toggle("hidden", !narrowed || shown === shownTicked);
    $("select-filtered-btn").textContent = shown === 1 ? "Tick this one" : `Tick these ${shown}`;
    $("deselect-filtered-btn").classList.toggle("hidden", !shownTicked);
    $("deselect-filtered-btn").textContent = !narrowed ? `Untick all ${shownTicked}` : shownTicked === 1 ? "Untick this one" : `Untick these ${shownTicked}`;
    $("invert-filtered-btn").classList.toggle("hidden", !narrowed);

    const hasSel = selCount > 0;
    $("preview-export-btn").disabled = !hasSel;
    $("download-export-btn").disabled = !hasSel;

    const masterCb = $("master-checkbox");
    if (masterCb) {
      const visibleSel = filteredEntities.filter((e) => e.selected).length;
      masterCb.checked = shown > 0 && visibleSel === shown;
      masterCb.indeterminate = visibleSel > 0 && visibleSel < shown;
    }
  }

  function isNarrowed() {
    return Boolean($("global-search").value.trim()) || activeTags.size > 0 ||
      Object.entries(columnFilters).some(([key, value]) => (key === "_selected" ? value && value !== "all" : value && value.trim()));
  }

  let refreshTimer = 0;
  // For typing: one refresh once the keys rest.
  function refreshSoon() {
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(refreshTableBody, 150);
  }

  function refreshTableBody() {
    clearTimeout(refreshTimer);
    lastCheckedIndex = null; // shift-click ranges refer to the previous row order
    applyFiltersAndSort();
    renderRows();
    updateCounters();
    renderActiveFilters();
    showGuide();
  }

  // What to do with the exported file.
  function includeSteps() {
    const { key, path } = exportPlace(currentFile);
    const code = (text) => { const c = document.createElement("code"); c.textContent = text; return c; };
    const link = document.createElement("a");
    link.href = `https://github.com/SoulSolistice/esphome_vitohome/blob/main/docs/quickstart_${currentLang}.md#${
      currentLang === "de" ? "4-die-auswahl-neben-die-geräte-yaml-legen" : "4-put-the-selection-next-to-the-device-yaml"}`;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = "Quick start";
    const steps = ["Save it as ", code(`catalogs/${path}`), " next to your device's YAML and add ",
      code(`${key}: !include catalogs/${path}`), " under ", code("packages:"), " there"];
    if (isCompanion(currentFile)) {
      steps.push(", below the ", code("catalog:"), " line. Your selection has to hold the same GFA faults, or ESPHome stops.");
    } else {
      steps.push(". ");
      steps.push(...faultTexts(), " ");
    }
    return [...steps, " ", link];
  }

  // Where faults of the burner control are ticked: the companion with their
  // texts, or the question for the chip that names it. Both are in the header
  // too, which a phone folds away.
  function faultTexts() {
    const link = $("gfa-companion-link");
    if (!gfaSlots().length) return [];
    if (!link.classList.contains("hidden")) {
      const companion = link.cloneNode(true);
      companion.removeAttribute("id");
      companion.className = "";
      return ["The GFA faults get their texts from a second file: ", companion];
    }
    if ($("gfa-companion-ask").classList.contains("hidden")) return [];
    const pick = $("gfa-companion-pick").cloneNode(true);
    pick.removeAttribute("id");
    pick.value = "";
    pick.setAttribute("aria-label", "Burner-control chip");
    pick.addEventListener("change", () => setGfaChip(pick.value));
    return ["The GFA faults show bare codes without the texts of your burner-control chip, which the hub logs as GFA=0x..: ", pick];
  }

  // The ticked slots of the burner control's fault history.
  const gfaSlots = () => entities.filter((e) => e.selected && /^gfa_fehler_\d+$/.test(e.props.id || "")).map((e) => e.props.id);

  function actionButton(text, action, title = "") {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    button.title = title;
    button.addEventListener("click", action);
    return button;
  }

  // The line above the table: what to do next.
  let exported = false;
  function showGuide() {
    const guide = $("guide");
    fillGuide(guide);
    // It only grows: what it gives up would move the rows.
    guide.style.minHeight = Math.max(guide.offsetHeight, parseFloat(guide.style.minHeight) || 0) + "px";
  }

  function fillGuide(guide) {
    const text = document.createElement("span");
    guide.classList.toggle("hidden", !entities.length);
    const selected = entities.filter((e) => e.selected);
    const undo = undoTicks ? [actionButton("Undo", undoBulkTick, "Back to the ticks before the last change of many")] : [];
    if (exported && !unsaved && selected.length) {
      text.append(`Exported ${count(selected.length)}. `, ...includeSteps());
      guide.replaceChildren(text);
      return;
    }
    if (selected.length) {
      const writing = selected.filter(writes).length;
      if (isCompanion(currentFile)) {
        text.append(`${selected.length} of ${entities.length} fault texts ticked. The selection from your unit's catalog has to hold the same ones.`);
        guide.replaceChildren(text, ...undo);
        return;
      }
      const effect = selected.length === 1
        ? (writing ? "it can change a setting in the boiler" : "it changes nothing in the boiler")
        : (writing ? `${writing} of them can change settings in the boiler` : "none of them changes anything in the boiler");
      if (opened) text.append(opened.text);
      text.append(`${count(selected.length)} ticked, ${effect}. The hub polls ${selected.length === 1 ? "what is ticked" : "each one"}: ` +
        "untick what you do not need, then export.");
      text.append(" ", ...faultTexts());
      if (opened && opened.action) undo.push(opened.action);
      guide.replaceChildren(text, ...undo);
      return;
    }
    if (isCompanion(currentFile)) {
      text.append("These texts belong to the GFA faults of your unit's catalog. Tick the same ones here as there, or all if you have them all.");
      guide.replaceChildren(text, ...undo, actionButton(`Tick all ${entities.length}`, () => bulkTick(entities, true)));
      return;
    }
    const found = entities.filter((e) => /^confirmed:/m.test(e.props._notes || "")).length;
    const source = !loaded || loaded.local ? "" : isList() ? `${count(entities.length)}, compared with Vitosoft's own data. `
      : `${count(entities.length)} from Vitosoft's own data, compared with it field by field` +
        `${found ? `, ${found} of them corrected or added from reads on a real unit` : ""}. `;
    text.append(source, isList() ? "Tick what you want, then export." : "Tick the ones you want in Home Assistant, then export them.");
    guide.replaceChildren(text, ...undo);
    const set = starterSet(entities.filter((e) => matchesGfaChip(e, activeGfaChip()) && !(setupApplied() && e.setupHidden)));
    if (!set.length) return;
    const start = actionButton(`Tick a starter set (${set.length})`, () => bulkTick(set, true),
      hasOverview(entities) ? "What Vitosoft's own overview of this unit reads; nothing that writes"
        : "Measured temperatures and the burner: Vitosoft has no overview for this unit. Nothing that writes");
    start.id = "starter-btn";
    guide.append(start);
  }

  function wasExported() {
    exported = true;
    unsaved = false;
    showGuide();
  }

  function downloadYaml(content) {
    const blob = new Blob([content], { type: "text/yaml;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = exportPlace(currentFile).path.replace(/^.*\//, "");
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 0);
    wasExported();
  }

  // actions: buttons under the message, for a page with nothing to go on with.
  function showStatus(msg, isError = false, actions = []) {
    const box = $("status-box");
    const text = document.createElement("p");
    text.textContent = msg;
    box.replaceChildren(text, ...actions);
    box.classList.remove("hidden");
    box.style.borderColor = isError ? "var(--stop)" : "var(--line)";
  }

  // One toggle chip per tag the loaded catalog carries, with its count.
  function buildTagChips() {
    const box = $("tag-chips");
    const counts = new Map();
    for (const ent of entities) for (const tag of ent.tags || []) counts.set(tag, (counts.get(tag) || 0) + 1);
    activeTags = new Set([...activeTags].filter((t) => counts.has(t)));
    box.replaceChildren();
    box.classList.toggle("hidden", counts.size === 0);
    if (counts.size === 0) return;
    const caption = document.createElement("span");
    caption.className = "tag-caption";
    caption.textContent = "Vitosoft tags:";
    caption.title = "From the catalog's '# vito:' lines: the circuit an entity's menu belongs to, " +
      "Vitosoft's overview screen, quick check and trend recorder, and the service access level. " +
      "'Burner control' marks the datapoints read in the burner control (access: gfa). " +
      "Switched-on chips must all match.";
    box.append(caption);
    for (const tag of sortTags([...counts.keys()])) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "tag-chip" + (activeTags.has(tag) ? " active" : "");
      chip.setAttribute("aria-pressed", activeTags.has(tag) ? "true" : "false");
      chip.textContent = `${TAG_LABELS[tag] || tag} (${counts.get(tag)})`;
      chip.addEventListener("click", () => {
        if (activeTags.has(tag)) activeTags.delete(tag); else activeTags.add(tag);
        buildTagChips();
        refreshTableBody();
      });
      box.append(chip);
    }
  }

  // The burner-control chip the table is filtered for: GFA datapoints listed
  // for other chips only are hidden, everything else stays. "" = all chips.
  function activeGfaChip() {
    return $("gfa-chip-label").classList.contains("hidden") ? "" : $("gfa-chip-select").value;
  }

  // One option per chip the loaded catalog's `gfa=` tags name, plus the chip
  // from the URL (the finder passes the unit's), preselected.
  function buildGfaChipSelect() {
    const chips = new Set();
    for (const ent of entities) for (const chip of ent.gfaChips || []) chips.add(chip);
    const label = $("gfa-chip-label");
    const sel = $("gfa-chip-select");
    label.classList.toggle("hidden", chips.size === 0);
    if (chips.size === 0) return;
    if (currentGfa) chips.add(currentGfa);
    const names = (resolveData && resolveData.gfa_chips) || {};
    sel.replaceChildren(new Option("all chips", ""));
    for (const chip of [...chips].sort()) {
      sel.append(new Option(`0x${chip}${names[chip] ? " — " + names[chip] : ""}`, chip));
    }
    sel.value = chips.has(currentGfa) ? currentGfa : "";
  }

  // Shows a catalog; false when the text holds none. keep: it is the one
  // shown before in another language, so its ticks and edits stay.
  function loadYamlContent(yamlText, label, keep = false) {
    const parsed = parseCatalogYaml(yamlText);
    if (!parsed.entities.length) return false;
    if (keep) takeOver(entities, parsed.entities);
    else if (reopening) {
      const { ticked, gone, lost } = reopenSelection(reopening, parsed);
      opened = { text: gone.length || lost.length
        ? `${count(ticked)} of your file ticked in today's catalog, with its names and limits. ${gone.length ? `Not in it: ${gone.join(", ")}. ` : ""}`
        : "Your selection is open in its catalog. " };
    }
    else if (isCompanion(currentFile)) for (const ent of parsed.entities) ent.selected = askedTicks.has(extendedId(ent));
    entities = parsed.entities;
    anchorRegistry = parsed.anchors;
    loaded = { file: currentFile, lang: currentLang, local: localFile, label };
    if (!reopening) opened = null;
    if (!keep) savedSetup = reopening ? selectionHead(reopening).setup : [];
    reopening = null;
    if (!keep) exported = false;
    unsaved = unsaved && keep;
    buildTagChips();
    buildGfaChipSelect();
    for (const ent of entities) {
      ent.setupHidden = null;
      delete ent.props._setup;
    }

    undoTicks = null;
    $("guide").style.minHeight = "";
    document.querySelector("header").classList.remove("no-rows");
    showTitle();
    updateGfaBanner();

    discoverColumns(entities);
    computeActiveColumns();
    $("status-box").classList.add("hidden");
    $("table-container").classList.remove("hidden");

    buildTableHeader();
    refreshTableBody();
    fitTable();
    return true;
  }

  // The page's address names the catalog shown.
  function writeCatalogToUrl() {
    const url = new URL(location.href);
    if (currentFile && !localFile) url.searchParams.set("file", currentFile); else url.searchParams.delete("file");
    url.searchParams.set("lang", currentLang);
    history.replaceState(null, "", url);
  }

  const findUnitButton = () => actionButton("Find my boiler", () => { location.href = $("finder-link").href; });

  // After a load that failed: the table, the lists and the address go on
  // with the catalog shown.
  function loadFailed(message, retry = null) {
    reopening = null;
    showStatus(message + (loaded ? ` The table still shows ${loaded.name}.` : ""), true, [
      ...(retry ? [actionButton("Try again", retry)] : []), findUnitButton(), actionButton("Load local YAML", () => $("file-input").click()),
    ]);
    if (!loaded) {
      $("catalog-title").textContent = "No catalog loaded";
      return;
    }
    currentFile = loaded.file;
    currentLang = loaded.lang;
    localFile = loaded.local;
    $("catalog-select").value = localFile ? "" : currentFile;
    $("lang-select").value = currentLang;
    writeCatalogToUrl();
  }

  // Opens a file from disk. A selection the editor exported opens in its catalog
  // when nothing of the file gets lost there; anything else is a list of its own.
  async function openFile(text, name, seq) {
    const source = selectionSource(text);
    const { chip, setup, edits } = selectionHead(text);
    let note = "";
    const inCatalog = () => {
      reopening = text;
      currentFile = source.file;
      currentLang = source.lang;
      $("lang-select").value = currentLang;
      if (chip) currentGfa = chip;
      fetchCatalog();
    };
    if (source) {
      const catalog = await catalogText(source.lang, source.file);
      if (seq !== loadSeq) return;
      if (catalog) {
        const { gone, lost } = reopenSelection(text, parseCatalogYaml(catalog));
        if (!gone.length && !lost.length) {
          inCatalog();
          return;
        }
        note = `Your file, as it is: ${lost.length === 1 ? "one line differs" : `${lost.length} lines differ`} from today's catalog, by your changes or because the catalog is newer. `;
      }
    }
    currentFile = name;
    localFile = true;
    if (chip) currentGfa = chip;
    if (!loadYamlContent(text, name)) {
      loadFailed(`${name} holds no datapoints of a vitohome catalog.`);
      return;
    }
    savedSetup = setup;
    if (source) {
      loaded.source = source;
      for (const ent of entities) {
        ent.selected = true;
        ent.recorded = edits.get(ent.props.id) || [];
      }
      const lost = missingLines(text, buildExportYaml(entities, anchorRegistry));
      if (lost.length) note += `An export leaves out ${lost.length === 1 ? "one line" : `${lost.length} lines`} of it, such as "${lost[0].trim()}": change this file in a text editor. `;
      opened = { text: note, action: note && actionButton("Tick them in today's catalog", () => { if (mayDrop()) inCatalog(); },
        "Opens the catalog with the same datapoints ticked, under its names and limits. What you added by hand stays out.") };
      refreshTableBody();
    }
    $("catalog-select").value = "";
    $("raw-link").removeAttribute("href");
    writeCatalogToUrl();
  }

  // The text of a catalog, from the site, the repository beside it or GitHub.
  async function catalogText(lang, file) {
    const path = catalogPath(lang, file);
    for (const url of [`catalogs/${path}`, `../example/catalogs/${path}`, RAW_BASE + path]) {
      try {
        const resp = await fetch(url);
        if (resp.ok) return await resp.text();
      } catch { /* try next candidate */ }
    }
    return "";
  }

  async function fetchCatalog(keep = false) {
    if (!currentFile) {
      showStatus("Pick your unit's catalog above, or let the finder name it.", false, [findUnitButton()]);
      $("catalog-title").textContent = "No catalog selected";
      return;
    }

    localFile = false;
    const seq = ++loadSeq;
    $("catalog-select").value = currentFile;
    const path = catalogPath(currentLang, currentFile);
    const rawUrl = RAW_BASE + path;
    $("raw-link").href = rawUrl;
    showStatus(`Loading example/catalogs/${currentLang}/${currentFile}…`);

    const text = await catalogText(currentLang, currentFile);
    if (seq !== loadSeq) return; // a newer selection superseded this one
    if (text && loadYamlContent(text, `example/catalogs/${currentLang}/${currentFile}`, keep)) {
      writeCatalogToUrl();
      fetchSidecar(seq);
      if (!keep) showTools(false);
      return;
    }
    const wanted = { file: currentFile, lang: currentLang };
    loadFailed(`The catalog ${currentFile} (${LANG_NAMES[currentLang]}) could not be loaded.`, () => {
      if (!mayDrop()) return;
      currentFile = wanted.file;
      currentLang = wanted.lang;
      $("lang-select").value = currentLang;
      fetchCatalog();
    });
  }

  $("global-search").addEventListener("input", refreshSoon);

  $("show-empty-cols").addEventListener("change", () => {
    computeActiveColumns();
    buildTableHeader();
    refreshTableBody();
  });

  $("clear-filters-btn").addEventListener("click", () => {
    $("global-search").value = "";
    columnFilters = {};
    activeTags = new Set();
    buildTagChips();
    buildTableHeader();
    refreshTableBody();
  });

  $("select-filtered-btn").addEventListener("click", () => {
    bulkTick(filteredEntities, true);
  });

  $("deselect-filtered-btn").addEventListener("click", () => {
    bulkTick(filteredEntities, false);
  });

  $("invert-filtered-btn").addEventListener("click", () => {
    const off = filteredEntities.filter((e) => e.selected);
    bulkTick(filteredEntities, true);
    setTicks(off, false);
    ticksChanged();
  });

  // On a narrow or low window: the controls folded away.
  function showTools(open) {
    document.querySelector("header").classList.toggle("tools-open", open);
    $("tools-btn").setAttribute("aria-expanded", String(open));
  }
  $("tools-btn").addEventListener("click", () => showTools($("tools-btn").getAttribute("aria-expanded") !== "true"));

  $("change-btn").addEventListener("click", () => showTools(true));

  $("table-view-btn").addEventListener("click", () => {
    const table = $("catalog-table").classList.toggle("as-table");
    $("table-view-btn").textContent = table ? "Show as list" : "Show all columns";
    fitTable();
  });

  // The list is as long as the page: back up to the search.
  $("to-search-btn").addEventListener("click", () => {
    window.scrollTo(0, 0);
    $("global-search").focus({ preventScroll: true });
  });

  // The unit's burner-control chip: the filter, the rules that test it and the
  // companion with its fault texts go by it.
  function setGfaChip(chip) {
    currentGfa = chip;
    const url = new URL(location.href);
    if (currentGfa) url.searchParams.set("gfa", currentGfa); else url.searchParams.delete("gfa");
    history.replaceState(null, "", url);
    buildGfaChipSelect();
    updateGfaBanner();
    computeSetup();
    refreshTableBody();
  }
  $("gfa-chip-select").addEventListener("change", () => setGfaChip($("gfa-chip-select").value));
  $("gfa-companion-pick").addEventListener("change", () => setGfaChip($("gfa-companion-pick").value));

  const exportMeta = () => {
    const setup = setupApplied() ? setupExportLines() : [];
    return { file: currentFile, lang: currentLang, ...(loaded && loaded.source), gfaChip: activeGfaChip(), setup: setup.length ? setup : savedSetup };
  };

  // The setup in the export header: the facts known and where from.
  function setupExportLines() {
    const settings = settingsOf(setupResult.facts).filter(({ info }) => info.value !== null);
    if (!settings.length) return [];
    return [
      `# Setup${ident.pl ? ` (probe list ${ident.pl})` : ""}: ${setupResult.hidden.size} entities hidden by Vitosoft's rules for:`,
      ...settings.map(({ name, info }) => `#   ${name}: ${factLabel(info.fact, info.value)} (${info.source})`),
    ];
  }

  $("setup-apply").addEventListener("change", refreshTableBody);

  $("preview-export-btn").addEventListener("click", () => {
    const yaml = buildExportYaml(entities, anchorRegistry, exportMeta());
    $("yaml-preview").value = yaml;
    $("modal-next").replaceChildren(...includeSteps());
    $("export-dialog").showModal();
  });

  $("download-export-btn").addEventListener("click", () => {
    const yaml = buildExportYaml(entities, anchorRegistry, exportMeta());
    if (yaml) downloadYaml(yaml);
  });

  $("modal-download-btn").addEventListener("click", () => {
    const yaml = $("yaml-preview").value;
    if (yaml) downloadYaml(yaml);
  });

  $("copy-yaml-btn").addEventListener("click", () => {
    const btn = $("copy-yaml-btn");
    navigator.clipboard.writeText($("yaml-preview").value).then(
      () => { wasExported(); btn.textContent = "Copied!"; setTimeout(() => { btn.textContent = "Copy to Clipboard"; }, 1500); },
      () => { btn.textContent = "Copy failed"; }
    );
  });

  $("close-modal-btn").addEventListener("click", () => {
    $("export-dialog").close();
  });

  $("catalog-select").addEventListener("change", () => {
    const picked = catalogFileOrEmpty($("catalog-select").value);
    if (!picked) return;
    if (!mayDrop()) {
      $("catalog-select").value = localFile ? "" : currentFile;
      return;
    }
    currentFile = picked;
    fetchCatalog();
  });

  $("lang-select").addEventListener("change", () => {
    const picked = langOrNull($("lang-select").value);
    if (!picked) return;
    currentLang = picked;
    try { localStorage.setItem("vitohome-lang", currentLang); } catch { /* ignore */ }
    if (currentFile && !localFile) fetchCatalog(Boolean(loaded) && loaded.file === currentFile); else writeCatalogToUrl();
  });

  $("file-btn").addEventListener("click", () => $("file-input").click());

  $("file-input").addEventListener("change", (ev) => {
    const file = ev.target.files && ev.target.files[0];
    ev.target.value = ""; // allow re-loading the same file after edits on disk
    if (!file || !mayDrop()) return;
    const seq = ++loadSeq;
    const reader = new FileReader();
    reader.onload = () => {
      if (seq !== loadSeq) return;
      const text = String(reader.result || "");
      openFile(text, file.name, seq);
    };
    reader.readAsText(file);
  });

  window.addEventListener("beforeunload", (ev) => { if (unsaved) ev.preventDefault(); });

  // The table ends at the window's bottom edge, so its horizontal scrollbar
  // stays in view. The sticky header's height changes with the setup panel,
  // the tag chips and the window width. A header that leaves less than
  // MIN_TABLE_PX gives the table the window below the header; the page then
  // scrolls to it. Where the header scrolls away, the table gets the window
  // above the export buttons. The list scrolls with the page.
  const MIN_TABLE_PX = 240;
  function fitTable() {
    const wrap = $("table-container");
    const header = document.querySelector("header");
    const top = wrap.getBoundingClientRect().top + window.scrollY;
    if (isList()) {
      wrap.style.maxHeight = "none";
      return;
    }
    const sticky = getComputedStyle(header).position === "sticky";
    let height = window.innerHeight - top - 16;
    if (!sticky) height = window.innerHeight - document.querySelector(".export-bar").offsetHeight - 16;
    else if (height < MIN_TABLE_PX) height = window.innerHeight - header.offsetHeight - 16;
    wrap.style.maxHeight = Math.max(MIN_TABLE_PX, height) + "px";
  }
  new ResizeObserver(fitTable).observe(document.querySelector("header"));
  new ResizeObserver(fitTable).observe($("status-box"));
  window.addEventListener("resize", () => {
    $("guide").style.minHeight = "";
    fitTable();
  });
  // Opening the setup panel's rule list changes the header most.
  document.addEventListener("toggle", fitTable, true);

  initParams();
  loadResolveJson();
  loadProbesJson();
  fetchCatalog();
}

if (typeof document !== "undefined") {
  initEditorUI();
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    parseCatalogYaml, buildExportYaml, parseTagLine, matchesGfaChip,
    CONVERTER_SCALE, WRITE_PLATFORMS, FIRMWARE_NAMES, cellError, editCell, takeOver, starterSet, selectionSource, selectionHead, missingLines, reopenSelection, shortNotes, exportPlace,
  };
}
