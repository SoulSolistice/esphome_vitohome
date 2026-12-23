# scripts

Tooling for producing and maintaining the datapoint catalog. The two tools here
are independent:

- `gen_catalog.py` reads a Viessmann Vitosoft **XML export** and emits a
  ready-to-include ESPHome package. This is the path you use to configure a
  device.
- `migrate_ecnViessmann.cmd` is a **development tool** that converts the
  Vitosoft SQL Server database into a portable SQLite file for offline
  inspection. It is not part of the ESPHome build or of catalog generation.

## `gen_catalog.py` — generate an ESPHome package

Per-device datapoint definitions (address, length, conversion, access type,
enums, units, borders) are not discoverable over the Optolink bus; they come
from Viessmann's Vitosoft data. `gen_catalog.py` reads the XML export of that
data and emits an ESPHome package with each datapoint on the right platform,
the correct converter, length, bit masks, units and a sensible poll interval.

It is stdlib-only and runs in a bare Python install.

### Input

Point `--data` at the directory holding the Vitosoft XML export. The generator
reads up to four files from it:

| File | Provides |
|---|---|
| `DPDefinitions.xml` | Device types, event links, enum value types, units, borders; from its table extensions (`ecnTableExtensionValue`), the `FunctionValue` a procedure without `PrefixWrite` is called with |
| `ecnEventType.xml` | Per-event Optolink address, lengths, bit position, read/write access, conversion |
| `ecnDataPointType.xml` | Identification ranges (group/ident, hardware/software index) used by `--identify` |
| `Textresource.xml` | ~350 UI strings per language (optional) |
| `Textresource_<culture>.xml` | Entity names, option labels and fault texts, one language per file (optional, but needed for readable names; see note) |

`DPDefinitions.xml` does not carry datapoint lengths; those live in
`ecnEventType.xml`, so keep the export files together in one directory.

> **Label source.** The slim `Textresource.xml` that comes with the definition
> export carries UI strings only (~350 per language) and **none** of the entity
> names. The full `Textresource_<culture>.xml` files of a Vitosoft installation
> (about 30 MB each, 18 languages, e.g. from the installer's
> `data\OFFLINE\…\` folder) carry all of them: entity names, option labels and
> 35,640 fault texts. Put them next to the other files. They are layered per
> label: the slim file < `Textresource_de.xml` < `Textresource_<culture>.xml`,
> and a label missing or empty in the chosen language falls back to German.
> Without them, entity `name:` falls back to the technical id with `_` turned
> into spaces, and options to `ecnEventValueType.Description` (pre-resolved
> German, ~87% coverage).
>
> German catalogs keep `Description` first for options: it is more specific than
> the shared UI label (per heating circuit) and has no hyphenation artefacts.
> Other languages use their translation, German where it is missing. The
> switch-vs-select decision is always made on the German labels, so a catalog's
> entity types do not depend on its language.
>
> **Units never come from the text files.** A unit label is translated
> (`kWh` is "кВтч" in Russian), sometimes empty, sometimes not a symbol at all
> (`ecnUnit.dBm` is "-dBm" in German). [`units.py`](units.py) maps every
> Vitosoft unit token to its Home Assistant / SI symbol and device class, so all
> languages carry the same units. A sign carried in the unit is applied as a
> filter: the RF level bytes are stored as magnitudes and become `dBm` with
> `multiply: -1` (unverified on hardware).

### Options

| Option | Purpose |
|---|---|
| `--data <dir>` | The Vitosoft XML export directory |
| `--list-devices` | List the device tokens (and identification ranges) in the export, then exit |
| `--identify <hex>` | Device identification (`group << 8 \| ident`), e.g. `0x20CB`; auto-selects the revision |
| `--hw <hex>` / `--sw <hex>` | Hardware / software index, used with `--identify` |
| `--f0 <value>` | F0, Vitosoft's extended identification at `0x00F0`, used with `--identify`: decimal as Vitosoft writes it (`30`), or the four hex digits the hub logs as `F0=0x1E00` (two bytes, little-endian: 30) |
| `--device <token>` | Generate for a named datapoint-type token, e.g. `VScotHO1_72` |
| `--profile {minimal,standard,full}` | How many datapoints to emit (default: `standard`). `full`: everything Vitosoft lists for the device. `standard`: the same without LON network-variable inputs (`nvi*`), which only a LON master fills -- without a LON module they read as `0xFF` "invalid" -- and without the LON-bound remote procedure readings (`access: rpc`: the LON participant list, a Vitocom's LON identity). `minimal`: writable values and scaled measurements only |
| `--include <regex>` / `--exclude <regex>` | Keep / drop events whose name matches |
| `--[no-]reachable-only` | Emit only datapoints the component can read over Optolink; drop `RPC`/`PROZESS`/`KBUS`/`OT` (default: on). `GFA_READ` (the burner control) is kept under KW and P300 and emitted with `access: gfa` and a `gfa=<chips>` tag (see Metadata tags). Under P300 a `Remote_Procedure_Call` that is a reading -- read-only, one record, an answer of known size -- is kept and emitted with `access: rpc` (and `prefix:` where it has a `PrefixRead`); a procedure that takes no value becomes a `button` of `type: action` (called with its `PrefixWrite`, else its `FunctionValue`), disabled by default under a warning, in every profile but `minimal`, and commented out when it resets settings or deletes stored data; and a heat pump's RPC fault buffer is fanned out into one raw slot per record (the record index as `prefix:`). `--no-reachable-only` adds them back — they need custom decode |
| `--order {address,group}` | Entity order: `address` (sorted by Optolink address) or `group` (by the Vitosoft navigation tree, with a section comment per group, titled as Vitosoft titles the menu in that language). Default: `group` with `--export-all`, `address` otherwise |
| `--culture {cs,da,de,en,es,fr,hr,hu,it,lt,nl,no,pl,ro,ru,sk,sv,tr}` | Language for entity names, option labels and fault texts (default: `de`); see the label-source note above. Units do not change. Home Assistant derives entity IDs from names, so changing the language of an installed catalog creates new entities |
| `--[no-]menu-datapoints` | Also take the datapoints a device carries only in its own Vitosoft menu tree, not in its direct datapoint list (default: on); see *Where a device's datapoints come from* below |
| `--[no-]device-id` | Emit a `device_id` diagnostic `text_sensor` and suppress the raw `0xF8`–`0xFB` reads (default: on) |
| `--[no-]partial-writes` | Emit writable fields that are smaller than their datapoint -- bit fields (`bit_mask`) and fields inside a block (`byte_offset`) -- as `number` / `select` / `switch`; the component writes them as a read-modify-write of the whole byte or block (default: on). `--no-partial-writes` keeps them all read-only. `--[no-]bitfield-writes` is the older spelling. See *Bit fields* and *Fields inside a block* below |
| `--[no-]error-history` | Emit `error_history` entities for the `FehlerHis*` slots (default: on) |
| `--[no-]error-codes` | Attach a fault-code map to those entities (default: on) |
| `--error-code-set {auto,vitosoft,openv,vd200,vd300,union}` | Which fault texts to attach to the system fault history (default: `auto`); see *Fault texts* below |
| `--gfa-chip <hex>` | The byte read from `GFA_Kennung` (`0x7650`), e.g. `24`: attach Vitosoft's texts for that burner-control chip to the GFA history slots (single device) |
| `--export-all` | Bulk mode: one catalog per token into `--out` (a directory) plus an `index.csv` manifest and a `resolve.json` lookup table — see below |
| `--export-filter <regex>` | With `--export-all`: only export tokens whose ID matches (e.g. `^V`) |
| `--export-suffix <ext>` | With `--export-all`: catalog file extension (default: `.yaml`) |
| `--out <file>` | Output file (default: stdout); with `--export-all`, the output **directory** |

### Fault texts

Fault-code meanings differ by device: the 2026 texts have 88 distinct sets
across 206 device types. With the full `Textresource_<culture>.xml` in `--data`,
the default `--error-code-set auto` attaches Vitosoft's own texts, in the
catalog language:

1. the device's own set (`viessmann.errorcode.<token>.<code>`; 144 of the 166
   catalogs with a system fault history have one);
2. else the generic Vitotronic set, but only for devices Vitosoft gives
   `ErrorType` 1 (Default): it is the boiler meaning, wrong for a Vitobloc CHP
   unit (`ErrorType` 4);
3. else no map: the code shows as raw hex.

Only an export without fault texts at all (slim `Textresource.xml` alone) falls
back to the hand-curated `vd300` map, as before. `--error-code-set vitosoft` is
`auto` without that fallback.

The burner-control (GFA) history is a different code space, keyed by the GFA
chip, which is a property of the installed unit, not of the device type. The
hub reads it at boot (`0x7650`, `GFA_Kennung`) and logs it with the
identification, `GFA=0x24 (NEC)` on VScotHO1_72. The sets differ by chip, not by device type, and 7
codes mean different things on different chips, so there is no safe default.
Two ways to attach them:

- **Companion package** (bulk export): `--export-all` writes
  `gfa/chip_<XX>.yaml` next to the catalogs, one per chip that has texts. It
  extends the catalog's GFA slots by id (`id: !extend gfa_fehler_01`, the map
  written once as a YAML anchor), so it is included next to the catalog:

  ```yaml
  packages:
    catalog: !include catalogs/vscotho1_72.yaml
    gfa: !include catalogs/gfa/chip_24.yaml
  ```

  The catalog finder offers the right one when the chip is entered.
- **`--gfa-chip 24`** (single device): the texts are written into the catalog
  itself.

Without either, the GFA slots show raw hex and say how to get the texts. The texts keep Vitosoft's own decimal prefix ("10: Flammenausfall in der
Sicherheitszeit"), the number the boiler display and the manuals use.

The hand-curated maps stay in [`fault_codes.py`](fault_codes.py) for explicit
use: `vd300` (Vitodens 300-W B3HA), `vd200` (Vitodens 200 WB2A), `openv`
(generic openv/community) and `union` (all three, most-specific wins);
openv-vs-VD200 disagreements are in `fault_codes.CONFLICTS`. On VScotHO1_72,
Vitosoft's own set covers all 94 `vd300` codes plus 16 more, and words 48 of
them differently, several with a different meaning (`0x49`, `0x4D`, `0x93`,
`0x9B`, `0x1D`).

### Entity names

Vitosoft UI names are not unique (one "Pegel" per RF participant, "nicht
belegt" for every unused slot), and ESPHome refuses two entities of one platform
with the same name. The members of such a group say in parentheses what sets them
apart, `Pegel (RF-Teilnehmer 0)`, and the catalog header says how many do. So
does a name of the base firmware (`Device identification`), which the catalog is
included into. `vitocatalog/qualifiers.toml` has the words, by pattern of the
technical id. One member without words keeps the plain name; several give their
address, `(Adresse 0xCF24)`.

A `/` in a name becomes U+2044 FRACTION SLASH, the look-alike ESPHome substitutes
itself (`/` is reserved as a URL separator: a warning now, an error from ESPHome
2027.7.0). The few names the generator makes up itself (`Letzter Fehler`,
`Geraete-Typ`, the weekdays of a switching program) are German in a German
catalog and English in every other.

### Where a device's datapoints come from

Vitosoft links datapoints to a device in two places: the direct
device -> datapoint table (`ecnDataPointTypeEventTypeLink`) and the device's
own menu tree (`ecnEventTypeGroup`), through which Vitosoft shows it. 150
devices carry datapoints only in their menus -- for `V200CO1x` its whole
`(A0)..(B5)` coding block, for `CU401B_S` its compressor hours and annual
performance factors -- so the generator takes both. `--no-menu-datapoints`
limits it to the direct table. Details: design_notes §8j.

### Fields defined twice

Several rows can describe one field (address, byte, bit and width; under GWG
also the access mode). Mostly they are variants of one datapoint: another
name, other borders, the same coding under two numberings ("(00) Anzahl
Kessel" and "(35) Anzahl Kessel"). Those fold into one entity, the first row. A
`number` then takes the range every one of them allows, with a NOTE: the maximum
system flow temperature at `0x5737` is 0..127 in one row and 20..127 in another.

Some carry another meaning: another coding address with another text, a list
of states against a quantity with a unit (`0x7740` is the presence of the EA1
extension or a servomotor's runtime in seconds), one coding number with another
text and range (`0x5705`: a temperature difference or a burner curve), another
unit, another scale (degrees and tens of degrees at `0x571F`) or another width. Which ones do is decided on the German names, so a unit has the
same entities in every language. Vitosoft links two definition families to some
devices (`NRF_*` and `Ecotronic_*` on the Ecotronic, `WPR3_*` and `WPR_*` on
the heat pumps), and gives two codings to one bit on the GWG BEM (0x05 bit 7:
(10) and (13)). Then the definition in the device's menus leads and keeps its
writes; the others follow as their own entities, read-only. Each carries a
NOTE that names the other definition and what tells them apart: that only the
lead is in the device's menus, the display rule that hides it ("Vitosoft
hides this one when Ecotronic_Beschickungsschema != 4"), or that nothing in
the export does. The catalog header counts them. Which one applies shows on
the unit; a finding in `confirmed.toml` then settles it.

### Hardware findings

The export is incomplete or wrong for some units: a datapoint the controller
has is missing from its device table, or a row declares a byte order the
firmware does not use. What a real unit showed goes into
`vitocatalog/confirmed.toml`, one `[[finding]]` per datapoint:

```toml
[[finding]]
tech = "GWG_Wasserdruck"          # the catalog's id:
action = "change"                 # confirm | add | define | change | drop
devices = ["GWG_VBES_03", ...]    # exact tokens; no other device is touched
checked = "read"                  # read | write (written and read back)
what = "big-endian: raw 01 71..01 7C is 1.27-1.33 bar"
unit = "0x2053 HW=0x01 SW=0x1E (BES)"
source = "SoulSolistice/esphome_vitohome#35"
set = { big_endian = true }       # Event fields to override
```

`confirm` marks a datapoint the device has as checked on hardware and changes
nothing else. `add` links a datapoint Vitosoft defines for another device
(`from` picks which one if the definitions differ; `group_of` puts it in the
menu group of a datapoint the device has). `define` describes one the export
has on no device: `set` gives at least `address`, `conversion`, `access_type`,
`block_length`, `byte_length`, `byte_position` and `fc_read`, and `name` the
display name per language (`{ de = "..", en = ".." }`). A define whose tech id
the export knows is refused, so a row Vitosoft has is always taken from there,
and so is one on bytes the device already reads. `change` overrides fields of
one it has (a changed `unit` also replaces the one on its value rows), `drop` removes it. A `drop` or `confirm` may name a list of
tech ids, `tech = ["..", ".."]`, one finding each. An added or defined entity whose name the
device already uses takes a qualifier (below); the existing one keeps its
name. The generator applies each finding only to the device tokens it
names. Add a token after a unit of that type confirmed the finding too, or
say in a comment above the entry why it holds there without one (a row every
listed device shares, whose other reading is impossible).
Each changed or added entity gets a `# confirmed:` line with the evidence, and
the catalog header counts them. A finding that does not fit the export (an
`add` the device already has, a `change` it lacks, an unknown field) stops the
run; a device token the export does not carry is a warning. `--findings PATH`
reads another file, `--no-findings` emits the plain Vitosoft data. The field
list and the checks are in `vitocatalog/confirmed.py`.

### Manual texts

Some Vitosoft names and option texts are bare codes or abbreviations
("Brennerstörung 0A", "SP-Betrieb") where a Viessmann service manual names
the cause. `vitocatalog/labels.toml` replaces them, one `[[label]]` per
datapoint:

```toml
[[label]]
tech = "GWG_Fehlermeldung"
devices = ["GWG_VBES_03", ...]
source = "service manual Vitodens 200 WB2 4-32 kW, 5681 359 (6/2000), ..."
name = { de = "Störungsmeldung", en = "Fault message" }

[label.options]
"0A" = { de = "Brennerstörung 0A: ...", en = "Burner fault 0A: ..." }
```

The same file settles options Vitosoft has two texts for that say different
things: the export describes 0 of the Vitocal's pool setting as "JA", the UI
texts call it "Nein". German catalogs show the one text, the others the other,
so without a label one unit would have two meanings. `tech` can be a list and
`devices` `["*"]`, every device that has the datapoint; `source` then says what in
the export settles it. A yes/no pair whose two texts contradict each other and
that has no label is not written.

It also translates names that are German in Vitosoft's English text, and
corrects names Vitosoft copied from another datapoint: "(C5) Flow - minimum limit
A1M1" is the English name of circuit 2's setting as well. The raw check
(`verify/`) compares the circuit, the compressor and the coding in every name
with the datapoint.

A label changes what an entity and its options are called, never what it
reads, and applies after the findings. An option value the export lacks is
added. Each relabelled entity gets a `# texts:` line with the source.
`--labels PATH` reads another file, `--no-labels` keeps Vitosoft's texts.
The checks are in `vitocatalog/labels.py`.

### Setup data

Vitosoft hides menus and datapoints while a display rule on other datapoints
holds: coding 00 at `0x7700` says which heating circuits exist, `0x7754`
whether solar is fitted. `vitocatalog/setup.py` turns the rules
(`ecnDisplayConditionGroup`, `ecnDisplayCondition`) into two files:

- `<stem>.setup.json` next to each catalog they touch (147): the reads
  (`probes`), the datapoints the rules test with their field, name, options
  and borders in the catalog's language (`facts`), the rules (`rules`: AND or
  OR over `==`/`!=` tests, raw values) and which entities a holding rule
  hides (`hides`). Vitosoft can list one field in several rows, such as one per
  burner-control chip: an entity is hidden when each of its `rows` is, by the
  row's own rules or because every menu the row sits in is hidden by a rule of
  that menu or one above it. Rules with `>`/`<` (live
  plausibility checks), nested rule groups and tests on a datapoint no probe
  can read are left out; a fact nobody knows hides nothing.
- `example/catalogs/probes.json`: per device id the union of its catalogs'
  reads, under an id that changes with the list (`20CB-2ffdf5`), and a
  default list of the 12 reads most device ids share. A list once published
  stays in the file, so the link of a firmware built from it keeps its
  meaning. A read is `AAAA/L`, the hex address and length, as the hub's
  `setup_probe:` takes it.

The P80 tests of the burner-control menus use the chip the hub reads at
`0x7650` (the link's `gfa=`). The catalog finder's setup firmware embeds the
lists; the hub reads them after the identification and logs the bytes in the
finder link; `web/setup.js` evaluates the rules in the editor.

### Device listing

Vitosoft records no protocol. `vitocatalog/devices.toml` lists the
controllers the catalog finder offers in its list, with the protocols to try:

```toml
[[device]]
id = 0x20CB
controller = "HO1"                # as on the type plate
products = ["Vitodens 200 / 300 with Vitotronic 200 (HO1)"]
protocols = ["P300", "KW"]        # in the order to try
confirmed = ["P300", "KW"]        # linked on a unit; needs `reports`
reports = ["reference unit, VScotHO1_72"]
source = "openv"                  # where `protocols` comes from, or "guess"
note = ".."                       # what is unsure
```

The seed is the openv device table, 38 ids; 18 controllers openv lacks are
added from Vitosoft's product names with `source = "guess"`. A report of a
unit that linked adds its protocol to `confirmed` and its issue to `reports`
(and replaces a guess as the source); a new id gets an entry with the report
as its source. Ids without an entry (meters, gateways, CHP units) stay out
of the finder's list; its search still finds them. The export copies the listing into
`resolve.json` (`devices`). For an id the listing lacks, the finder says P300,
then KW (GWG for `0x2053` and `0x2054`), and marks it as a guess. The checks
are in `vitocatalog/devices.py`.

### Metadata tags and product names

Every entity Vitosoft places in a menu gets one comment line above it with
Vitosoft's own grouping, for the catalog editor (`web/editor.html`, which shows
them as a *Tags* column and as filter chips; ESPHome ignores them):

```yaml
  # vito: circuit=hk1 overview trend
  - platform: vitohome
    name: "Raumtemperatur A1M1"
```

| Tag | From |
|---|---|
| `circuit=hk1`..`hk6`, `dhw`, `solar`, `boiler`, `cascade`, `mbus` | `LogicalGroupMapping` of the device's menu holding the datapoint, or of its nearest parent menu that sets one; several when Vitosoft shows it under several (`circuit=hk1,dhw`). `cascade` is value 25, which Vitosoft does not list but uses only on the cascade menus |
| `level=td` | the device's `ecnsysEventTypeGroup~<token>~CodeAccessLevelTD` menu: shown at the service access level only |
| `overview` / `trend` | the device's `~Overview` / `~Trending` system menu: Vitosoft's overview screen and trend recorder |
| `quickcheck` | the datapoint's `Option` carries `Schnellcheck` (the devices' own `~Quickcheck` menus are empty in the 2026 export) |
| `gfa=20,24` | a burner-control datapoint (`access: gfa`): the chips whose process-value menu lists it on the device, as the byte `GFA_Kennung` reads. Vitosoft's display rules on P80 (`0x4050`) decide which chips a menu shows for: the bare `35_FA_VSKO` menu `23`, `_GFA` `20`, `_DOVER…` `22`, `_NEC` `24`, `_ViCC…` `27`, `_OEFA` `41`/`42`, `_Scot` `21` and on ten device types also `25` and `26`. A menu without a rule takes what the rules give a menu of that name elsewhere; six OEFA datapoints carry a rule of their own (`41` only). Rows that decode alike at one address are one entity with the union of their chips; rows that decode differently (P09 at `0x4009`: rpm on most chips, % on GFA and DOVER) are separate entities. No tag: in no chip's menu |

They come from the table extensions in `DPDefinitions.xml` and the menu tree;
the catalog header counts the tagged entities. The same extensions give a
type's `ShortName` / `ProductName` ("VT 200 (HO1C)", "Vitodens 3xx-W/F mit
Vitotronic 200 (Typ HO1C), ..."; 177 of 399 types, German in every language):
the catalog header shows them, and `index.csv` (`short_name`, `product_name`)
and `resolve.json` (`short`, `product`) carry them for the finder and the
editor.

### Signedness

The component decodes `div2` and `div10` signed and everything else unsigned.
The generator overrides that, with the reason as a comment:

- `signed: false` on a `div2`/`div10` datapoint Vitosoft declares unsigned
  (`Parameter` `Byte`/`Int`/`Int4`) **and** whose lower border is 0 or above, or
  which is one byte without a border: a 1-byte 0..127.5 degC temperature would
  turn negative above 63.5 degC. The unsigned types alone are not trusted: they
  contradict the borders on 27 rows, including the outdoor sensor at `0x0800`.
- `signed: true` on any other converter where the lower border is negative, or
  where Vitosoft declares the value signed (`SByte`/`SInt`/`SInt4`): the
  Vitotwin's outside temperature (`0x1300`, raw / 64) has no borders and would
  read 1023 degC at -1 degC. Not on a duration or an energy, which only count
  up, nor where the upper border is past the signed range. A temperature of two
  bytes or more without a border is signed whatever its type.

Details: design_notes §8h.

### Limits

A `number` takes its limits and step from the row, in the converted unit. Some
heat-pump rows give them in raw units although the row scales the value:

- the step, where the limits are no whole number of steps apart (a cooling curve
  of 0..3.5 step 1, or -15..40 step 10): it is multiplied by the scale;
- the limits too, which only the row beside it shows: the second compressor's
  hot gas limit is `Div10` with 1000..1400, the first one's `Div10` with
  100..140.

Others have no conversion although the same quantity has one on the next
circuit: a mixer's active zone of 20..400 at `0x201F`, of 2..40 K at `0x2018`.
`vitocatalog/row_fixes.py` lists the rows of both kinds, each with what shows
it: the datapoint it agrees with, a Vitosoft text, or a default value. For four
(`WPR_extWE_Niveau_extWEMischer`, the solar pump's kick and the two EVI dead
bands) it is only that the whole number cannot be meant; what they write stays
inside the row's raw limits.

The scale of ten more heat-pump rows is open: compressor speeds of up to 600 Hz
at `0x54C0`..`0x54C6`, fan voltages of 100 V at `0x7D27` and three beside it.
They may be tenths, but nothing in the export settles it. They keep the raw
row's scale and limits.

Each carries a NOTE. A step below one raw step is raised to it, and limits
between two raw steps make the entity read-only.

### Bit fields

A datapoint with `BitLength` 1..8 is a field of one byte that other datapoints
share (GWG EEPROM `0x0005` holds eight coding flags). Every such field except a
read-only single bit is emitted with a native `bit_mask` (converters.md, *Bit
fields*), and the mask line cites the export:

```yaml
    bit_mask: 0xF0  # Vitosoft BitPosition 0, BitLength 4 (MSB-first)
```

A writable bit field in a 1-byte datapoint (every GWG bit field) is written as
a read-modify-write of that byte. One in a wider block (the `Neptun_*` outputs
of VScotHO1_72) is written in block mode, see below. Read-only, with a `NOTE`
saying why:

- an inferred scale (fractional stepping on `NoConversion`, e.g. SPR30), which
  no write has confirmed;
- a block that block mode refuses (below);
- everything, with `--no-partial-writes`.

### Fields inside a block

A field smaller than its block is read with the whole block (`length` = the
block, `byte_offset` = the field, even `0`), as Vitosoft does: WO1C heat pumps
answer nothing shorter. GWG, procedure answers (`access: rpc`), burner-control
reads, big-endian values (`rotatebytes`) and blocks above 48 bytes keep the
field's own length. A 3-byte
sensor block with a status row in the export also gets `status_offset: 2`, so a
sensor that is not fitted shows unknown instead of 0 °C.

The device writes its whole datapoint: on VScotHO1_72 a 1-byte write into a
2-byte block stored our telegram's checksum byte in byte 1 (design_notes §5b,
§8g). So a writable field smaller than its block -- at `BytePosition > 0`, or
narrower than the block at its base, bit field or not -- is emitted in **block
mode**: `address` = the block base, `length` = the block, `byte_offset` = the
field (even `0`), plus `byte_length` and `bit_mask` where they apply, and a
`NOTE: writes are a read-modify-write of the whole N-byte block`. The component
reads the block, replaces the field, and writes the whole block back.

```yaml
  - platform: vitohome
    name: "Neptun ZP Drehzahl"
    address: 0x7953
    length: 2
    byte_offset: 1
```

It stays read-only, with the reason in its `NOTE`, when:

- the block also holds a **read-only** datapoint -- live data that a block
  write would restore from a stale read (checked over all of the device's
  datapoints, before `--profile` / `--include` filtering);
- the block is larger than 16 bytes (`MAX_RMW_BLOCK`), or the field wider than
  4 bytes;
- it is a command register with a separate state address
  (`COMMAND_STATE_ADDR`);
- `--no-partial-writes` is given.

The weekday Schaltzeiten, written 8 bytes per day as vcontrold does, are
generated by their own path and are not affected.

### Weekly programs

Vitosoft's `MappingType` says which shape a weekly program has
(design_notes §8m). `PhaseCT` (the boiler programs, 7 days of 8 bytes) becomes
seven `text` entities per program, decoded and writable, whatever the token is
called (`Vitotwin_2100_Zeitprogramm_HK1` too). The heat-pump programs (`HydroCT`,
`HydroPhaseCT*`) are addressed per record -- the next program starts
BlockFactor addresses on -- so each day is a 24-byte read at base + day *
records-per-day (`0x9200`, `0x9208`, ... for `NKU_Tagesprogramm_HK1`). The
export does not describe their records, so they become seven read-only
`text_sensor` entities of `type: raw` per program, disabled by default.

The `ConversionFactor` / `ConversionOffset` columns on `NoConversion` bit fields
are stale copies of the last `MultOffset` row and are ignored. An enum whose own
option values do not fit its field is a contradiction in the export and becomes
a comment: `SM1_Sensor_*_Status_GWG` declares 7 bits but lists `128` ("Nicht
verwendet", the sibling `0x80` flag), and decoding it as 7 bits showed
"Unterbrechung" on a unit with no SM1 module installed.

### On/off states

A two-option enum whose labels are an on/off pair (Ein/Aus, an/aus,
aktiv/inaktiv, Ja/Nein, freigegeben/gesperrt, vorhanden/nicht vorhanden)
becomes a `switch` when writable. Read-only with off = 0, it becomes a
`binary_sensor`, which reads any non-zero byte as on: the relay, pump and
burner-stage states. Other two-option enums are choices ("individuell / autom.
nach Heizzeiten", "REGELBETRIEB / AUS" as the effect of an external block) and
stay selects or enum text sensors.

### Icons

Home Assistant picks the icon of an entity with a `device_class`. The others
get one from their Vitosoft token through `ICON_RULES` (constants.py), the
first match winning: pumps `mdi:pump`, burners `mdi:fire`, compressors
`mdi:heat-pump`, mixers and valves `mdi:valve`, counters of starts and cycles
`mdi:counter`, faults `mdi:alert-circle-outline`, identification numbers
`mdi:identifier`, codings `mdi:cog-outline`, and so on. Tokens are the same in
every catalog language, so a German and an English catalog carry the same
icons. An entity no rule matches has none.

### Composite entities

After the datapoints, `vitocatalog/composite.py` builds entities from the
catalog's own (P300 and KW catalogs):

- `water_heater:` a template water heater over the DHW setpoint number and a
  DHW temperature sensor, picked by id in a fixed order
  (`Bedien_WW_Solltemperatur` before the codings; `TiefpassTemperaturwert_STS1`,
  `TiefpassTemperaturwertWW1`, ...). Its lambdas name both by `id()`; the
  catalog editor exports them with it. 122 catalogs.
- `climate:` the component's climate per heating circuit with a whole-degree
  room setpoint (`BedienRTSolltemperatur<circuit>`) and an operating-mode
  select (`BedienteilBA_GWG<circuit>`). The presets are the select's options,
  read and written at its address. Heat or off comes from Vitosoft's German
  label (Heizen + WW, Dauernd Normal, Dauernd Reduziert: heat; Nur WW,
  Abschalt: off), in that order, so a bare mode call from Home Assistant writes
  the first; a label the rules do not know leaves the circuit without one. 35
  catalogs, 93 circuits.

The editor hides a composite when its setup hides an entity it is built from
(no DHW heating, no second circuit). On the reference unit (VScotHO1_72,
2026-12-01) Heizkreis 1 read setpoint 20 °C and "Heizen + WW"; the water heater
read its setpoint, and its tank sensors 20.0 °C, the value of a unit without a
cylinder, which the setup hides.

### Examples

List what the export contains:

```
python3 scripts/gen_catalog.py --data <export-dir> --list-devices
```

Generate for a device by identification (the values the hub logs at boot, e.g.
`Device: 0x20CB (VScotHO1) HW=0x03 SW=0x51`):

```
python3 scripts/gen_catalog.py --data <export-dir> \
    --identify 0x20CB --hw 0x03 --sw 0x51 \
    --profile standard --out my-heater.vitohome.yaml
```

If several device types share the id and the export gives them no
hardware/software-index range to tell them apart (Dekamatik cascades, M-Bus
meters, which carry serial-style extensions), `--identify` stops and lists them
instead of picking the first one; name the token with `--device`. Earlier
versions silently took the first row.

Or name the datapoint-type token directly:

```
python3 scripts/gen_catalog.py --data <export-dir> --device VScotHO1_72 \
    --profile standard --out my-heater.vitohome.yaml
```

### Bulk export (`--export-all`)

`--export-all` runs the generator for **every** device token with the flags you
pass, writing one catalog per unit into `--out` (a directory) and an `index.csv`
manifest alongside. A unit that produces no Optolink-reachable datapoint is
recorded in the manifest and skipped (no file); one bad unit never aborts the
batch.

```
python3 scripts/gen_catalog.py --data <export-dir> \
    --export-all --culture en --out catalogs/
```

`index.csv` maps every token to its file and identification signature (`ident`,
`hw_index`, software-index and F0 ranges), the linked-event and emitted-entity
counts, a `status` (`ok` / `skipped: …` / `error: …`), and Vitosoft's short and
product name where it has them.

`resolve.json` is written alongside. It holds the answer of the `--identify`
matching rules for every device id, hardware index and software index, plus
each token's file, status and number of entities (`entities`, and `writes` for
those that change something in the controller). The [catalog finder](https://soulsolistice.github.io/esphome_vitohome/)
(`web/` in this repository, published by `.github/workflows/pages.yml`) reads
it, so the page carries no copy of the rules. `tests/unit/test_resolve_index.py`
runs `web/lookup.js` under Node against `Catalog.resolve()`. It does not depend
on the language. To preview the finder and the editor locally with this
checkout's pages and data, assemble the site as Pages does and serve it:
`bash scripts/assemble_site.sh` writes `_site/`, then
`python -m http.server 8000 --bind 127.0.0.1 -d _site` and open
<http://127.0.0.1:8000/>. Without the assembled files the pages fall back to
the copies on GitHub's `main`.

Bulk mode orders entities by group (`--order group`) unless you say otherwise,
which is how the catalogs in [`example/catalogs/`](../example/catalogs/) were
produced — so a re-export diffs against them entity by entity instead of
reordering every file. Pass `--order address` for the address-sorted layout.
Each unit gets its own fault texts (see *Fault texts*), so a bulk export needs
no `--error-code-set`.

The committed set, German and English, is regenerated in one go with

```
bash scripts/export_catalogs.sh <export-dir>
```

which writes `example/catalogs/de/` and `example/catalogs/en/` (same files,
each with its `index.csv` and `gfa/` companions) and the shared
`example/catalogs/resolve.json` (which also lists the GFA chips), and
refuses to run without the full `Textresource_de.xml` / `Textresource_en.xml`.

After regenerating, check the result against the component's config schema:

```
bash scripts/validate_catalogs.sh --all
```

includes every catalog into a minimal device config and runs `esphome config`
on it. Without `--all` it checks the sample CI runs on every push.

### Using the output

Include the emitted file from your device YAML and define the `vitohome:` hub
(and `uart:`) yourself:

```yaml
packages:
  heater: !include my-heater.vitohome.yaml
```

Every emitted entity but the unit's type and numbers and the last fault is
`disabled_by_default: true`, so you opt in to each one from Home Assistant. Always run `esphome config`, then `esphome compile` /
`run`, before relying on a value — not every address answers on every firmware.

To facilitate the interpretation of the datapoints' naming, an overview of the
Viessmann nomenclature has been established in
[`docs/datapoint_acronyms.md`](../docs/datapoint_acronyms.md)

## Checking the catalogs against the raw export

`verify/` reads the Vitosoft XML a second time, without the generator's code,
and compares every entity of both languages with its raw row. Run it after a
change to the generator or a new export (about 90 seconds, on Windows inside
WSL):

```bash
VITOSOFT_DATA=<export> bash verify/run.sh all       # the four checks below
VITOSOFT_DATA=<export> bash verify/run.sh control   # planted errors: can it fail?
bash verify/run.sh write                            # needs no export; CI runs it
```

| Check | Holds when |
|---|---|
| `fresh` | the committed catalogs are what the generator writes from the export |
| `fields` | every entity reads its row's bytes as the value, and has the name, unit, option and fault texts Vitosoft gives it; days, fault slots, climates and other names of the generator are the right ones; the setup file hides an entity when Vitosoft's display rules do, tried for each setting alone and for 60 random setups per catalog |
| `writes` | every writable entity writes only what its row allows, in its own heating circuit, and its states, presets and procedures do what they are called |
| `complete` | every row is an entity, or left out for a stated reason |
| `write` | every value a catalog offers survives encoding, the merge into its block and decoding |

Not compared: device and state classes, icons, categories, poll intervals,
decimals, and the comments apart from the ones that say what a state means. Any
other key of an entity is compared; one the check does not know fails it. Of the
`# vito:` tags only the burner-control chips (`gfa=`) are compared; the others and
the menu headings group datapoints in the editor.

A catalog differs from its row on purpose in about 800 places: hardware
findings, labels, rows that contradict each other. `verify/expected.tsv` lists
each with both values, and the check fails on any other set. After a wanted
change, `--accept` behind `fields` or `writes` takes over that check's differences
and prints each new one; read them like code.

## `migrate_ecnViessmann.cmd` — Vitosoft database to SQLite (development tool)

A one-time Windows utility that exports the Vitosoft SQL Server database
(`ecnViessmann.mdf`) to a portable SQLite file. If you have the Vitosoft XML you
already installed Vitosoft, which ships a SQL Server instance, so the engine is
already present; this script uses it once to produce a SQLite copy you can query
offline without SQL Server.

This is a maintenance and inspection convenience for working with the catalog
data. It is not consumed by `gen_catalog.py` (which reads the XML export) and is
not part of the ESPHome build.

**Prerequisites:** `sqlcmd`, `sqlite3`, the export tool, PowerShell, and the two
companion scripts in this folder (`verify_counts.ps1`, `verify_encoding.ps1`).

**Configuration:** set the source `.mdf` / `.ldf` paths and the tool paths in
the configuration block at the top of the script before running. The script
operates on **copies** of the database files and detaches (never drops) the
working database, so the source files are never at risk.

**Verification:** after export it checks per-table row counts
(`verify_counts.ps1`) and text encoding (`verify_encoding.ps1`); the encoding
check catches UTF-16 to UTF-8 transcoding errors that a row-count comparison
cannot detect. Both exit non-zero on a discrepancy.
