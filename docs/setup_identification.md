# Setup identification

Status: built and run on hardware. The device listing with the finder's
unit list (section 3), the rules and probe lists (5.3), the hub's
`setup_probe` (5.4), the extended link and its notification in Home Assistant
(7), the editor's setup panel (8) and the finder's setup firmware wizard (2)
exist; config checks, native, unit and headless tests pass.

Hardware run, 2026-11-29, on the reference unit (VScotHO1_72, `0x20CB` HW
`0x03` SW `0x51`, ESP32-C3 on Ethernet), list `20CB-2ffdf5` (67 reads):

| | P300 | KW |
|---|---|---|
| Outcomes | 41 answered, 26 refused (error frame) | 67 answered, the same 26 as `0xFF` fill |
| Link | one line, 82 characters of `pv` | one line, 146 characters of `pv` |

Both read the same values, which the owner confirmed: coding 00 = 1 (A1, one
direct circuit, no DHW heating), HK1 direct, HK2 and HK3 absent, no solar, no extension, LON
module. The editor hides about two thirds of the entities the rules touch on
`vscotho1_72`. The refused reads are addresses of other
VScotHO1 revisions in the device ID's list.

Second run, 2026-12-01, same unit, with the setup firmware as the finder's
generator writes it (adapted only for Ethernet, the device name and a local
component path):

- The probe and the link repeat the first run: 41 of 67 answered, the same
  82 characters of `pv`.
- `on_finder_link` sent the notification 6 s after boot, once Home Assistant
  was connected. With "Allow the device to perform Home Assistant actions"
  off, Home Assistant rejected it and logged the call with the whole link as
  an ERROR of `homeassistant.components.esphome.manager`; the *Send finder
  link* button sent it again. With the option on, the notification is in
  Home Assistant's Notifications panel (the bell in the sidebar, not a pop-up),
  with "Open the catalog finder" linking the whole 177-character link, and
  the "Finder link" text sensor holds the same link.
- `setup_probe` from a package, merged into a hub defined in the main YAML,
  validates as one hub with both lists and gives the same link on the unit
  (section 12).
- The serial reads answer, but do not carry the type plate's serial
  (section 4).

A catalog lists every datapoint Vitosoft defines for a device type. An
installation has fewer: one heating circuit instead of three, no solar, no
mixer extension. This document describes an identification firmware that finds
a unit's protocol, identification and setup, and how the finder and the editor
turn that into a preselection the user then checks.

## 1. Boundaries

| Stage | Runs | Knows |
|---|---|---|
| Generator (`scripts/gen_catalog.py`) | offline | Vitosoft's definitions and display rules, the device listing |
| Hub (`components/vitohome`) | on the ESP | the identification it reads, and a list of addresses from its YAML |
| Finder and editor (`web/`) | in the browser | the catalogs, the rules, the device listing |

- The hub reads and reports raw bytes. Which addresses it reads comes from its
  YAML; what a value means stays in the generated data.
- Catalogs stay complete. The editor hides entities; it never removes them.
- Every derived fact is a guess with a source. The user confirms or overrides
  it.
- The identification firmware only reads.
- Only Vitosoft's display rules decide, and only what they test is probed. A
  coding that changes behaviour but hides nothing (LPG operation 82, output
  functions 33/34/36/39, "Extern Sperren" d6) is not read, and there are no
  rules of our own: their coding numbers and meanings differ per controller
  generation, which would not scale over the catalogs.

## 2. Flow

```mermaid
flowchart TD
  A[Finder without parameters] --> B[Controller type, or don't know]
  B --> C[Protocol guess from the device listing]
  C --> D[YAML: hub with protocol and probe list]
  D --> E[User adds board, UART pins and WiFi, flashes]
  E --> F{Link within the start-up window?}
  F -- no --> G[Listing names the next protocol]
  G --> D
  F -- yes --> H[Identification, then probes]
  H --> I[Hub logs the extended finder link]
  I --> J[Finder resolves the catalog]
  J --> K[Editor applies the setup values]
  K --> L[User checks the setup, selects, exports]
  L --> M[Final firmware]
```

1. The finder (`web/index.html`) without parameters offers an identification
   firmware next to its paste field.
2. The user picks the unit from the list (section 3), searches for a product
   name or the controller type from the Vitotronic's type plate (HO1, KW2,
   WO1C, ...), or ticks "don't know".
3. The finder shows the protocol from the device listing (section 3), with its
   source and whether a unit confirmed it on hardware. Of several ticked
   units it takes the first protocol all of them talk; GWG only when every one
   is a GWG unit, for the others never answer it.
4. The finder writes the YAML: the base firmware (section 2.1) with the
   protocol set, the board, pins and Wi-Fi secret names the user picked, and
   the probe lists of the device IDs the unit search matched plus the default
   list (on "don't know", the default list only). The page is static: it
   can't compile.
5. Without a link, the hub logs an error after the start-up window (90 s, or
   three poll intervals if longer). The finder names the next protocol.
6. With a link, the hub runs the identification it runs today, then the probes
   (section 5), and logs the extended finder link (section 7).
7. The finder resolves the catalog as today and opens the editor with the probe
   values.
8. The editor shows the derived setup (section 8). The user checks it, selects
   datapoints and exports the final YAML.

### 2.1 Base firmware

[`example/vitohome-base.yaml`](../example/vitohome-base.yaml) is the
firmware every step builds on, and the config to report problems with:

- One block of substitutions holds everything that differs between setups:
  device name, protocol, chip (`esp32_variant`, `esp32_board`), logger UART
  and the two Optolink pins. A second block switches log level and frame
  logging (frame lines log at DEBUG, so `logging_frames: "true"` needs
  `logging_level: DEBUG`), a third names the component's repository and ref.
- `min_version: 2026.12.0`, the oldest ESPHome the component accepts, so an
  old Device Builder fails with ESPHome's own message.
- Wi-Fi with a recovery access point and captive portal, encrypted API and OTA.
- Logs over the chip's own USB port where it has one, so both UARTs stay free
  and the logs stay readable without network.
- The link (`connectivity`) and identification (`device_id`) entities, Wi-Fi
  signal, uptime, version, restart and safe-mode buttons.
- No datapoints. The catalog goes under `packages:`, and the probe list
  (section 5.4) is one more key on the hub.

The header lists what to adapt before flashing: ESPHome version, chip and
logger UART (a table per chip family; ESP8266 swaps the `esp32:` block and
logs with `baud_rate: 0`), pins and strapping-pin warnings, Ethernet instead
of Wi-Fi, secrets, protocol. The defaults suit the reference board, an
ESP32-C3. `esphome config` passed on 2026.11 for ESP32-C3, -S3,
-S2, -C6, the classic ESP32 and the ESP8266, and it rejects a logger UART the
chip lacks.

**Adapting it in the wizard.** Built in `web/index.js` (start page) and
`setupFirmwareYaml()` in `web/setup.js`. The finder does not hand out the file
unchanged. Before the download it asks for:

- the chip family (the list above), which sets `esp32_variant`, a default
  `esp32_board` and `logger_uart`, or writes the ESP8266 form;
- the Optolink pins, with the chip's strapping pins flagged;
- the Wi-Fi secret names (default `wifi_ssid`, `wifi_password`); an Ethernet
  board keeps the step of replacing `wifi:` by hand, since the PHY and its
  pins vary per board;
- the device name;
- the unit: a search over Vitosoft's product names and the device listing's
  controller types and products. It matches device IDs, each ticked, and
  presets the protocol from the listing. A product name alone is ambiguous
  ("Vitodens 300" matches five IDs, 0x20C0-0x20CB) but harmless here: the
  firmware carries a probe list for each, and the hub picks its own after
  the identification. Where the IDs start with different protocols the page
  says so.

What the page cannot know stays as a checklist next to the download: the
ESPHome version in use (2026.12.0 or newer), the board's PlatformIO name if it
is not the default one, that the secrets exist under the names the file uses,
and that the pins match the wiring. A user who skips the wizard gets the same
list from the file's header.

## 3. Device listing

The protocol is a compile-time choice (`protocol:`, default `P300`). Vitosoft
records none: its `ecnDatapointType` rows carry only Id, Name, Description,
StatusEventTypeId and Address. The product name doesn't decide it either:

- Vitosoft has 123 product names, with spelling variants ("Vitodens200 / 300"
  and "Vitodens 200 / 300") and combined names.
- 27 of the 201 catalogs with datapoints have no product name, all 21 GWG
  catalogs among them.
- "Vitodens 200" covers 6 device IDs (HC1, HC2 and HO1, each in two lines) and
  18 catalogs.

The controller type decides it. A hand-kept file next to `confirmed.toml`,
`scripts/vitocatalog/devices.toml`, holds one entry per device ID:

| Field | Content |
|---|---|
| `id` | device ID (`0x20CB`), optionally with an HW/SW range |
| `controller` | controller type as on the type plate (`HO1`) |
| `products` | product names, free text |
| `protocols` | in the order to try (`["P300", "KW"]`) |
| `materials` | material numbers from reports |
| `source` | openv, Vitosoft or an issue |
| `confirmed` | protocols a unit confirmed on hardware |

The generator copies it into the finder's lookup data, `resolve.json` or a
file next to it.

The seed is the community table at
<https://github.com/openv/openv/wiki/Ger%C3%A4te> (46 rows). Entries take its
facts with openv as the source, not its text. Its rows fall into three groups:

| Group | Device IDs or controller types |
|---|---|
| GWG | `0x2053`, `0x2054` |
| KW only | Vitotronic 050 HK1M, HK1S, HK1W, HK3S, HK3W; 100 GC1, KC2; 150 KB1; 200 GW1, KW1, KW2; 300 GW2, KW3 |
| P300 and KW | HC1, HC2, HO1, MW1, MW1S, MW2, KO1B, KO2B, FO1, the WO1x heat pumps |

Two heat-pump rows (`0x2048` V200WO1, `0x2049`) list P300 only; another
`0x2048` row lists both. Some rows are unresolved ("(KW??)", "300,KW2", rows
without an ID). The table covers 38 of the 100 device IDs in the catalogs.

Of the other 62, 18 are controllers: the Vitotronic B, C and E/I types
(`0x209D`, `0x20A1`, `0x20A2`, `0x20A6`, `0x20A7`, `0x20A9`, `0x20AE`,
`0x20BB`-`0x20BF`), the heat pumps `0x204A` and `0x204C`, the Vitovalor
`0x20E3`, the wood boiler `0x2032` (in openv without a protocol) and the
Ecotronic `0x2034`/`0x2035`. Vitosoft names them, with the type-plate code
("Vitotronic 100 (Typ KC2B / KC4B)"); their protocols are guessed from the
generation, P300 first, then KW, with `source = "guess"`. The remaining 44
are not offered: M-Bus meters, WILO pumps, Vitocom and Vitogate gateways,
Vitotwin, Vitobloc CHP units, OpenTherm, BESS, the EA2 extension, ids
without a Vitosoft product name (Dekamatik, Dekatel, VBC701) and virtual ids.

Built as `scripts/vitocatalog/devices.toml` (fields as above, plus
`reports`, the issues or units behind `confirmed`, and `note`), 56 entries.
The export copies it into `resolve.json` as `devices`. The finder shows the
protocol on every match and, without an identification, offers the listing
as a list grouped by product family (Vitocal, Vitodens, Vitotronic, ...):
each entry names its products, its id and the protocol it starts with,
marked "confirmed" or "guess". Picking one sets the id, its probe list and
the protocol, and shows Vitosoft's product names of the id's catalogs (for
`0x20CB` "Vitodens 2xx-W/F B2HA/...", "Vitocrossal 100 ...", "Vitosorp
200-F ...") so the user can check the choice. The search finds the same
names. An id the listing lacks gets P300, then KW (GWG for `0x2053` and
`0x2054`), marked as a guess.

The listing grows from reports. An issue template asks for the hub's `Device
identification` line, the protocol that linked, the controller type and product
from the type plate, and the first 7 digits of the serial number.

### Serial and material numbers

The 16-digit serial number on the type plate starts with the 7-digit material
number of the product, the "Herstell-Nr." the service manuals list variants by
(confirmed on the reference unit, section 4). Vitosoft's
schema has tables for material numbers, and the export leaves them empty:
`vsmSTDocumentDatapointTypeLink`, `vsmSTSparepartList`, `vsmSTProductCatalog`
and `vsmEquipmentReference` have 0 rows in the SQL export and in both XML
exports. `materials` therefore fills from reports only. A material number pins
the product variant, and with it the controller type and protocol. It says
nothing about the setup, which the installer sets by coding.

## 4. Identification

`0x00F8`-`0x00FB`, on P300 and KW also `0x7650` (burner-control chip) and
`0x00F0` (F0), each fail-soft
([design_notes.md](design_notes.md), section 6).

### GWG operating unit

On `0x2053` Vitosoft tells VBEM, VBES, VWMS and VBT2 apart by the hardware
index at `0xFA` (0x01, 0x02, 0x08, 0x10). The VR20 reports 0x01 with a BES as
well: two BES units on #35 do, and one of them reported 0x01 again with a BEM
fitted. The finder offered them `gwg_vbem_*`. `be` reads `0xFF` with either
panel, and the EEPROM is the same with BES, BEM and none: the VR20 keeps both
coding sets.

The XRAM tells the panels apart. Two logs from one unit (#35, 2026-11-30 and
2026-12-01: BES, none, BEM, BES; 208 dumps over ten hours, three power
cycles):

| XRAM | BES | none | BEM |
|---|---|---|---|
| `0x10`, `0x11` | `0E 0E` | counts down | `0F 0F` |
| `0x67` | `03` | `0F` | `0F` |

Bytes that differed in one log only (`0x93`, `0x2E`, `0x6B`, `0x8E`) follow
the operating state or the restart. Vitosoft's export has 12 XRAM rows, at
`0x00`, `0x3A`, `0x3D`, `0x40`, `0x42` and `0x88`; none reads these
addresses.

For `0x2053` the hub reads XRAM `0x0010` length 2 and `0x0067` length 1 after
`0xF8`, fail-soft, and adds the three bytes raw: `PANEL=0x0E0E03 (BES)` in
the identification line, `&panel=0E0E03` in the link. `0x67` = `03` is a BES
whatever `0x10`/`0x11` read (`0E 0E`, or `01 E6` after the BES was plugged
back in), `0F 0F 0F` a BEM, anything else names none. The finder then looks up
by the panel's hardware index (0x02 VBES, 0x01 VBEM) where the read one is
0x01 or 0x02, and says so; the hub's log name follows the same rule
(`gwg_panel_hw`, `setup_probe.h`). Two BES reads on one unit, three BEM reads
on two, three without a panel on two: the finder asks for a report if the
catalog does not fit.

Optional addition: the serial numbers at `0xF000` (controller,
`HWHerstellNrRegelung`) and `0xF010` (boiler, `HWHerstellNrKessel`), 16 bytes
each. Vitosoft lists them for 48 device types (Vitotronic boilers and heat
pumps, Vitovalor, Vitosorp) and, under other names, for 23 VBlock and
storage-management types. VScotHO1, VScotHO1_4 and VDensHO1 don't have them.
They are read fail-soft like `0x7650`; a value counts only if all 16 bytes are
ASCII digits. The full serial identifies one appliance, and links get pasted
into issues, so the hub logs and links only the first 7 digits.

On the reference unit (VScotHO1_72, 2026-12-01) both answer with 16 ASCII
digits, as does "Sachnummer Regelung" at `0x08E0` (7 digits). Neither serial
starts with the Sachnummer, and the two serials start differently: the
controller has a serial of its own. The B3HA service manual (5459 996, 2014)
names its appliance variants by 7-digit "Herstell-Nr." in the spare-parts
lists (7452947-7452949, 7498628, 7542556-7542559). The serial on the unit's
type plate starts with one of them, 7542557: the first 7 digits of the
appliance serial are its variant. Neither serial read over the Optolink is
that one, though: `0xF010` "Herstellnummer Kessel" starts 7454873 and
`0xF000` 7539778, numbers of the parts, not of the appliance. On this unit
the reads do not give the variant, so the hub does not read them, and the
listing's `materials` come from the type plates in reports.

## 5. Setup probes

### 5.1 Vitosoft's display rules

Vitosoft hides menus and datapoints depending on the values of other
datapoints. Two tables of the export hold the rules:

- `ecnDisplayConditionGroup`, 5,737 rows: Id, Name, Type, ParentId,
  EventTypeIdDest, EventTypeGroupIdDest. The destination is a menu (4,608
  rows) or one event type (1,101). Type 1 joins its conditions with AND (1,543
  rows), Type 2 with OR (4,194). 28 groups have a parent.
- `ecnDisplayCondition`, 14,980 rows: ConditionGroupId, EventTypeIdCondition,
  EventTypeValueCondition (an `ecnEventValueType` Id), Condition,
  ConditionValue. Condition 0 is `==` (11,830 rows), 1 is `!=` (3,132), 2 is
  `>` (2) and 4 is `<` (16). The last two compare live sensor values for
  plausibility and are left out.

A group that holds hides its destination. An entity in several menus stays
visible while any of them is. Vitosoft can also list one field in several rows,
such as `VSKO_Scot_P1` and `VSKO_Scot_CES_P1` in the menus of different
burner-control chips; the catalog has one entity for them, which stays visible
while any of the rows is. The option labels of coding 00 at `0x7700` ("1
A1", "2 A1 + DHW", "3 M2", "4 M2 + DHW", "5 A1 + M2", "6 A1 + M2 + DHW") bear
this out: on VDensHO1 the DHW overview hides at 1, 3 and 5, the M2 overview at
1 and 2; on VScotHO1_4 the DHW overview hides unless the value is 2, 4 or 6.

148 of the 201 catalogs with datapoints have `==` or `!=` rules. Where a
catalog has rules, they reach a median 23% of its event types (quartiles 16%
and 29%; VScotHO1 32%, V200KW2 17%). One setup hides fewer.

### 5.2 What the rules test

The probes read the datapoints the rules test:

- Per catalog: a median of 29 reads, at most 151 (CU401B_S).
- Per device ID, merged over its catalogs: 61 IDs with 2,643 reads in all, at
  most 151 (`204D`). VScotHO1 alone has 27, all VScotHO1 variants 72.
- Most shared: `0x7700` (131 catalogs), `0x7776` (123), `0x572E` (119),
  `0x083D` (106), `0x27A0` (104).

| Setup fact | Datapoints |
|---|---|
| System scheme (A1, M2, DHW) | coding 00 `0x7700`; on heat pumps `0x7000` and the equipment bits `0x07C0`-`0x07CF` |
| Heating circuits | `0x2520`, `0x3520`, `0x4520` (`HKx_Kennung`) |
| Remote controls | `0x27A0`, `0x37A0`, `0x47A0` |
| Solar | `0x7754`; on heat pumps `0x7A00`, `0x07C7` |
| Extensions | `0x572E`, AM1 `0x7732`, EA1 `0x7735`, `0x7794`, `0x779D` |
| Communication module | `0x7776` |
| Fitted sensors | sensor status, e.g. `0x083D`, `0x089C` |
| Burner control | P80 `0x4050` (`access: gfa`) |

GWG catalogs have no rules. The KM-bus participant bitmap at `0x00AB` concerns
about 4 of the 199 entities in `gwg_vbem_36`.

The generator handles two details:

- One address, several decodings. Vitosoft reads `0x7700` as the scheme byte,
  as a constant and as a bit (`K00_Mischererweiterung_KM`), and `0x7776` three
  ways. Rules go out in raw form: address, byte position, mask, values.
- Datapoints without an entity. 7 of the 33 addresses VScotHO1's rules test
  have no entity in its catalog (`0x082C`, `0x083E`, `0x3520`, `0x5702`,
  `0x6770`, `0x772A`, `0xA30B`). Their decoding comes from Vitosoft directly.

### 5.3 The probe list

Built (`scripts/vitocatalog/setup.py`). Per catalog, `<stem>.setup.json` holds
the reads, the facts (the datapoints the rules test, with field, name, options
and borders in the catalog's language), the rules and which entities they
hide; 147 catalogs have one, 61 KB for `vscotho1_72`, 5.1 MB per language in
all, mostly option labels. Per device ID, `example/catalogs/probes.json` holds
the union of its catalogs' reads under an ID that changes with the list
(`20CB-856792`, 72 reads), plus a default list of the 12 reads most IDs share.
The export keeps every list once published, so the link of an older firmware
stays readable. GWG has no rules and no lists.

A read is `AAAA/L`: the block whole where it is at most 8 bytes, as the
catalog reads it, else its first bytes when the field starts there. Left out:
rules with `>`/`<`, the 28 nested rule groups, and tests on datapoints no
probe can read (KBUS, RPC). P80, which the burner-control menus test, is the
chip at `0x7650` the identification already reads.

### 5.4 The hub

Built (`components/vitohome/setup_probe.h`, `identify.h`, `ident.cpp`):

```yaml
vitohome:
  protocol: P300
  setup_probe:
    - device: 0x20CB
      list: 20CB-856792
      reads: ["2520/1", "7700/1", "7776/1", "0A10/2"]
    - list: any-dadafd        # any other device ID
      reads: ["7700/1", "7754/1"]
```

After the identification the hub takes the list of the device ID it read, or
the one without a device, and reads each entry once after the
identification (`ident.cpp`), before regular polling. It keeps per read
the outcome (answered; refused, a P300 error frame; silent, anything else) and
the bytes, and judges nothing. The lists are static arrays (4 bytes per read);
at most 200 reads of 1-8 bytes per list. Config checks refuse GWG, a list
without `identify_device`, and two lists for one ID. KW answers take 13-140
ms, so the 151 reads of the largest list (`204D`) take seconds.

## 6. Answers and checks

| Protocol | Address the unit doesn't serve | What a probe shows |
|---|---|---|
| P300 | error frame with code 01 (VScotHO1_72) | present or absent |
| KW | `0xFF` fill (`F7 40 50 01` answered `FF` on VScotHO1_72); an unknown telegram type gets no answer | plausible or not; an address the unit uses for something else returns real bytes |
| GWG | `0xFF` in every byte; a silent datapoint doesn't answer | plausible or not |

The finder and the editor check each value against the generated decoding:

- Length.
- The option set. A coding has 2-7 options, so a random byte passes 1-3% of
  the time.
- Borders for numbers.
- Digits for the serial.
- `0x00` is often a valid option ("no solar"); `0xFF` counts only where it is
  an option.

Each entry ends up present (a P300 answer), plausible, implausible, absent
(error frame) or unanswered. Only the entries of the resolved catalog count.

## 7. The extended link

The hub logs
`https://soulsolistice.github.io/esphome_vitohome/?id=20CB&hw=03&sw=51&gfa=24&f0=1E00&pl=20CB-2ffdf5&pv=…`.
`pv` is base64url without padding over two bits per read (0 answered, 1
refused, 2 silent; four reads per byte, the first in the top bits) followed by
the answered reads' bytes in list order. The list gives each read's length,
so nothing else separates them. Opened, the link goes straight to the
editor, where the user trims the catalog, when it names one catalog for sure:
the software index in a listed range and F0 matched where it decides (an
unlisted hardware index does not matter, the software index picks). Otherwise
the finder stays: an unlisted software index, several candidates, no
catalog, or a link logged without `pv` whose value lines still need pasting.
The editor's *Catalog finder* button returns with `finder=1`, which keeps
the finder. `dump_config` repeats the link, for a log
client that connects later.

The median list encodes to 67 characters, the largest (`204D`, 151 reads, 334
bytes) to 496. ESPHome's logger cuts a line at `tx_buffer_size`, 512 bytes by
default, prefix included. Values over 300 characters are logged as numbered
`Setup values n/m:` lines after the link; the finder's paste field takes the
link line with them.

**Fingerprint.** A single short value (a hash of the setup) would fit any
limit, but the finder is a static page: it could not turn a hash back into
values without a table of every setup seen. Having the hub evaluate the rules
and send only the facts would need the rules on the ESP, 5 MB over all
catalogs and a firmware per catalog revision. The raw bytes in base64url are
4/3 characters per byte instead of 2 for hex, stay decodable by the page alone
and hold for every catalog revision of the device ID. Home Assistant's 255
character limit applies only to the setup firmware's text sensor (below).

**To Home Assistant.** The hub's `on_finder_link:` runs with `url`, the whole
link with `pl` and `pv`, once the identification and the probe are done; a
`type: finder_link` button (`send_finder_link()`) runs it again. The setup
firmware uses it for a persistent notification, whose Markdown makes the link
clickable and has no length limit:

```yaml
vitohome:
  on_finder_link:
    - wait_until:
        condition:
          api.connected:
            state_subscription_only: true
        timeout: 10min
    - homeassistant.action:
        action: persistent_notification.create
        data:
          notification_id: ${device_name}-finder-link
          title: "Viessmann setup"
          message: !lambda 'return "... [Open the catalog finder](" + url + ") ...";'
```

The probe usually ends before Home Assistant connects; an action sent then is
lost, hence the wait. Home Assistant runs device actions only with "Allow the
device to perform Home Assistant actions" ticked in the device's ESPHome
integration options, which is off by default; the finder's checklist says so,
and the button sends the link again once it is on. A fixed `notification_id`
replaces the previous notification. The base firmware has neither, so a
final firmware built from it does not notify on every boot.

The setup firmware also shows the link in a template text sensor, "Finder
link", published first in `on_finder_link`, to copy from the entity's
dialog. Home Assistant drops a state over 255 characters (it shows unknown),
so a longer link publishes a note pointing to the device log
instead. With every read answered, the links of 56 of the 62 probe lists
fit; the six heat-pump lists (`0x2048`-`0x204D`, up to 599 characters) do
not.

## 8. Editor

Built (`web/editor.js`, `web/setup.js`). With `id`, `hw`, `sw`, `f0`, `gfa`, `panel`,
`pl` and `pv` in its URL (the finder passes them on) and the catalog's setup
data:

- A setup panel: the device and its protocol from the listing, the burner
  control, the probe list with how many reads answered, were refused or went
  unanswered, and the number of entities the setup hides and of those a rule
  would hide once its settings are known.
- One row per setting, under "Settings of your heating": the bytes read, the
  outcome (answered, implausible, refused, silent, unread), the value used and
  its source (probe, gfa, manual), and a selector to set it by hand or force
  unknown. Facts read from the same byte are one setting, with the options of
  all (`settingsOf`): `0x7700` is four facts on `VScotHO1_72`. A value outside
  a fact's options or borders counts as unknown for it. Unknown hides nothing.
  Values set by hand go into the URL (`set=tech:value;…`).
- "Hide what this setup excludes" applies the rules; a "Hidden by setup"
  column names the rule behind each hidden entity ("(00) Heizkreis-
  Warmwasserschema is one of 1: A1, 2: A1 + WW").
- A line above the table lists every filter in effect (setup, burner-control
  chip, tags, search, column and selection filters), each removable with a
  click, with the count shown.
- The export header names the probe list and the settings it went by.

Without probe values the panel offers the facts for manual input. Not built:
keeping the setup datapoints in the export as diagnostic entities.

## 9. Checks by the user

- Protocol: the link comes up.
- Identification: the finder resolves the catalog, as today.
- Setup: the codings on the unit's display, or the setup entities in Home
  Assistant after the final flash.
- Reports of all three feed the device listing.

## 10. Limits

- Vitosoft's rules describe the menus of its service tool. A datapoint they
  leave visible may still not answer; a hardware check stays necessary.
- On KW and GWG, memory that holds another value can pass a check.
- GWG has no rules. There the identification firmware gives the identification
  only.
- The device listing is hand-kept: 56 of the 100 device IDs, 38 from openv,
  18 with guessed protocols. Meters, gateways and CHP units are not listed.
- The finder doesn't build binaries; the user still compiles.

## 11. Build order

1. Device listing and the finder's protocol guess. Done.
2. Generator: the rules and the probe lists. Done.
3. Editor: the setup panel, manual input, the filter line. Done.
4. Hub: `setup_probe`, the extended link, native tests, the hardware run on
   VScotHO1 over P300 and KW. Done.
5. Finder: the setup-firmware wizard and its YAML output. Done.
6. The issue template for reports.

Answered on hardware (2026-12-01):

- A package can add `setup_probe` to a hub defined in the user's YAML:
  ESPHome merges it into `vitohome:`, and the unit gave the same link as
  with the list in the hub.
- The serial numbers are not read: the type plate's serial starts with the
  variant's Herstell-Nr., the ones read over the Optolink do not (section 4).

## 12. Open questions

- What the 28 nested groups mean; they are not evaluated.
- Whether the final export keeps the setup datapoints by default.
- Whether XRAM `0x10`/`0x11` and `0x67` tell BES and BEM apart on other
  VR20 units (section 4). A VWMS or VBT2 unit has not reported.
