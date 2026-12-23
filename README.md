# esphome_vitohome

An [ESPHome](https://esphome.io) external component for Viessmann heating
controllers over the Optolink (optical) interface. It speaks three Optolink
protocols — P300/VS2, KW/VS1 and GWG — and exposes controller datapoints to Home
Assistant as `sensor`, `binary_sensor`, `text_sensor`, `number`, `select`,
`switch` and `event` entities, plus a hub-fed Optolink connectivity
diagnostic and a force-refresh `button`.

vitohome targets ESP32 boards and works under both the ESP-IDF and Arduino
frameworks. It is developed and tested against a VScotHO1 unit (device
`0x20CB`). It implements the P300 (VS2) protocol (the default) and KW (VS1),
both confirmed on a VScotHO1. GWG is also selectable via the `protocol:` option:
its reads are confirmed on three units (device `0x2053`), of its writes **only
EEPROM writes, on one unit**, and not every access mode answers on every unit
(see [docs/gwg_protocol.md](docs/gwg_protocol.md)). Selecting GWG logs a warning at
compile time. If the configured protocol doesn't establish a link within the
start-up window (90 s, or three poll intervals if that is longer), the
component logs an error, reports the link offline and raises its error status,
and keeps trying: a boiler that was off when the ESP booted is picked up, and
identified, once it answers. Feedback from anyone running GWG is welcome.

## ⚠️ Read this before writing to your controller

**This project is not affiliated with Viessmann.** It is independent and
unofficial, built by reverse-engineering an undocumented protocol from
community sources. The authors are not heating engineers.

**Reading is low-risk. Writing is not.** A wrong write can leave you with no
heat — and, in winter, frozen pipes — or scalding hot water, disabled frost
protection, a burner cycling far more than it should, or a controller
configuration you cannot restore without a service visit. Lowering the DHW
setpoint below about 60 °C, or disabling a disinfection programme, carries a
legionella risk. **Write down the original value of anything you change, before
you change it.**

**No claims are made regarding the hardware safety chain.** How rigorously a
hardware unit enforces safety-limits or value-sanity is unknown and should not
be relied upon.

**Datapoint names are not authoritative.** Labels here come from
reverse-engineered tables, not from Viessmann documentation, and a plausible
name is not proof that an address means what it says. This project has hit
exactly that: a GWG datapoint labelled *Brennerlaufzeit* (burner operating
hours) returned a **decreasing** value across consecutive polls — a counter
cannot do that, so either the label, the address or the framing was wrong.
Under GWG the same address is genuinely a different datapoint in different
access modes: address `0x01` is five of them across four modes. Read a
datapoint and watch it behave sensibly before you ever write to it.

**Where a write lands is unknown.** We do not know whether a given controller
holds a written value in RAM, in RAM with a periodic commit to non-volatile
storage, or writes straight to EEPROM. GWG is the only protocol that even hints
at this, because it names the access mode — and there, the writable datapoints
are explicitly the EEPROM ones (`EEPROM_WRITE` and `BE_WRITE`; see
`scripts/gen_catalog.py`). EEPROM cells have a finite write endurance, and we
do not know the figure for these controllers.

**So do not put writes in fast-firing automations.** A write on every state
change, or a periodic write "to keep things in sync", can accumulate hundreds
of thousands of cycles a year. Write on deliberate user action or on a real
change, and rate-limit it. This is the most likely way to do lasting damage
with this component, and it is entirely avoidable.

Use at your own risk. There is no warranty; see [`NOTICE.md`](NOTICE.md) for
licensing and trademarks.

## Features

**Entity platforms.** Every ESPHome entity type that maps to a Viessmann
datapoint is supported, so most of a controller can be surfaced without custom
lambdas:

- `sensor` — numeric datapoints (temperatures, hours counters, volume flow,
  pump power, modulation), with a per-converter scale and optional
  single-byte extraction from a larger block (`byte_offset`).
- `binary_sensor` — bit-masked status flags, plus a hub-fed **connectivity**
  diagnostic (`device_class: connectivity`) that reflects the Optolink link
  itself rather than any single datapoint.
- `text_sensor` — six kinds: `enum` (mapped value → label), `error_history`
  (fault-history slot: code byte + timestamp, decoded against a fault-code
  map), `device_id`, `ascii` and `utf16` string fields, and `raw` hex.
- `number` — writable numeric setpoints (setpoints, heating-curve slope and
  level), with min/max/step and the usual ESPHome `mode:` (`box`, `slider`,
  `auto`). `number`, `select` and `switch` also write fields that share their
  byte or block with other datapoints (`bit_mask`, `byte_offset`) as a
  read-modify-write of the whole byte or block, so the neighbours go back
  exactly as read.
- `select` — writable enumerated settings, including devices whose read and
  write addresses differ (`state_address`).
- `switch` — writable on/off registers, likewise supporting a separate
  read-back address (`state_address`).
- `text` — per-day **switching-time programs** (Schaltzeiten): the four
  ON/OFF switch-points of a day edited as a human-readable string, packed
  back into the device's 8-byte binary format.
- `climate` — see below.
- `event` — fires a Home Assistant logbook **event** when a fault-history
  code changes (new code, `cleared`, or `unknown`), complementing the
  polling `error_history` text sensor.
- `button` — a **force-refresh** button that re-queues every datapoint on
  demand (also callable from automations as `id(hub).refresh_all()`).

**Distinctive functionality.** Beyond plain read/write datapoints, the hub
provides several things you would otherwise have to build by hand:

- **Device-clock sync ("boiler NTP").** With a `time:` source and
  `time_sync:`, the hub keeps the controller's own real-time clock aligned
  with Home Assistant / SNTP time. Nothing is written until the time source
  has actually synced since boot (its `on_time_sync` fired); a time the ESP
  merely carried over a reboot is not trusted. It reads the device clock,
  compares it, and writes the corrected time **only when the drift exceeds a
  configurable threshold** — then reads it back to verify. The Viessmann
  weekday byte is written with the device's own convention, read off its
  clock (counted from Sunday, from Monday, or Monday=1..Sunday=7). So the heater's
  built-in clock (which drives its Schaltzeiten) stays correct without ever
  touching the front panel.
- **Native `climate` entity.** A heating circuit is exposed as a Home
  Assistant climate card: the target temperature drives the room setpoint,
  and the controller's operating modes (Betriebsart) are exposed as presets.
  It handles the real-device wrinkle that the **command** address written to
  set a mode differs from the **state** address read back, mapping each
  read-back value to the preset that produced it.
  Each preset must declare `mode:` (`heat`, `off` or `auto`) — the coarse HVAC
  mode the card shows for it. Several presets may share one (Normal and
  Reduziert are both `heat`); a bare mode call from the HA thermostat card or a
  voice assistant then writes the **first** preset with that mode, so list order
  decides the default and `esphome config` warns naming the winner. Declaring a
  Standby/Frostschutz preset as `off` rather than leaving it to default is the
  point: it used to default to `heat`, which could turn the heating off in
  response to a request to turn it on.
- **DHW as a `water_heater` card.** Domestic hot water can be presented as a
  native Home Assistant water-heater entity built entirely from existing
  datapoints (tank temperature, writable setpoint, effective read-back) —
  see `example/vitohome-dhw.yaml`; no extra C++.
- **Interactive scan console.** A `scan_result` text sensor plus
  `queue_raw_read` / `queue_raw_write` lets you read or write an arbitrary
  address at runtime (`queue_raw_rpc` makes a P300 remote procedure call,
  `queue_raw_gfa_read` reads the burner control; with `raw_access: unrestricted`,
  `queue_raw_op` sends any telegram of any layer, e.g. `p300 r 05 1000 16`, and
  with `unsafe_raw_writes` an open frame in the link's protocol, e.g.
  `gwg f 01 43 01 01 04`, also with its timing, e.g.
  `gwg f 01 ~30 AE 16 01 04 / 2`) and sweep address ranges — useful for
  identifying datapoints on an unknown unit. The `vitohome.raw_op` action
  queues a spec from an automation. These interactive operations preempt
  normal polling so the console feels immediate. Results less than 100 ms
  apart reach Home Assistant as the last one (the API's `batch_delay`); the
  log has each.
- **Boot-time device identification.** The hub reads the controller
  identification (`0xF8`–`0xFB`) once at start-up and logs the family, HW and
  SW index; the result is pushed to any `device_id` text sensor.

**How it reads and writes, safely.** A single prioritized dispatcher shares
the one optical link across every entity: **identification → interactive scan
console → user writes → background clock-sync → routine reads**. A slider drag
or mode change therefore never waits behind a full poll cycle, while the
non-urgent clock sync yields to everything a person is waiting on. Entities
that read the same datapoint (the flags of one coding byte, the fields of one
block) share one telegram per poll cycle instead of sending one each. Values are
decoded in double precision and narrowed to `float32` only at publish time, so
large counters don't lose resolution; a datapoint reports unavailable only
after several consecutive read failures, not on a single transient glitch.

**Catalog generator.** The repository ships a generator that turns a Viessmann
Vitosoft export into a ready-to-use YAML datapoint catalog for a specific
controller, complete with units, device classes, the device's own fault texts
and the correct converters, in any of Vitosoft's 18 languages. The committed
catalogs come in German and English (`example/catalogs/de/`, `…/en/`) — see
[`scripts/README.md`](scripts/README.md) and the `example/` catalogs.

**Finding the catalog for your unit.** At boot, and again whenever a log
viewer connects, the hub logs the controller's identification and a link to
the [catalog finder](https://soulsolistice.github.io/esphome_vitohome/), for example:

```
Device identification: 0x20CB (VScotHO1) HW=0x03 SW=0x51 GFA=0x24 (NEC)
Find the matching datapoint catalog: https://soulsolistice.github.io/esphome_vitohome/?id=20CB&hw=03&sw=51&gfa=24
```

`GFA=` is the burner-control chip (read from `0x7650` on P300/KW units that have
one). It selects the burner-control fault texts, which the finder adds as a
small companion file next to the catalog.

`F0=0xXXYY` appears on units that have Vitosoft's extended identification at
`0x00F0` (on P300/KW; the link then carries `&f0=XXYY`). The hub passes the two
bytes on raw; the finder reads them as Vitosoft does, one little-endian number
(`F0=0x1E00` is F0 30, the `_30` of `VScotHO1_200_30`), and uses it where a
software-index range covers several variants (the Vitodens/Vitocrossal
`VScotHO1_200*` and `VScotHC1_200*` families at software index `0xC8` and
above) and ignores it everywhere else.

`PANEL=0x0E0E03 (BES)` appears on GWG units with id `0x2053` (`&panel=` in the
link): three bytes of the VR20's XRAM that tell the operating unit: the last
reads `03` with a BES, and all three read `0F 0F 0F` with a BEM. The VR20
reports hardware index 0x01 with either panel, so the finder picks the VBES or
VBEM catalog by these bytes. They come from three units
([#35](https://github.com/SoulSolistice/esphome_vitohome/issues/35)); a report
from another helps.

Open the link, or paste the `Device` line into the finder, to get the catalog
file for that controller. When the link names one catalog for sure, it opens
the catalog editor right away, where you trim the catalog to what you use;
its *Catalog finder* button leads back. The device id alone is not enough: most ids cover
several catalogs that differ by software index. The finder runs in the browser
from a generated table; the ESP does not need internet access. Opening the link
sends the identification, and with the setup firmware the setup values, in the
URL to GitHub Pages, like any page request; the finder itself does not store
them.

**No identification yet, or a new unit.** The finder's start page writes a
setup firmware: the [base firmware](example/vitohome-base.yaml) for your ESP
board and Wi-Fi secrets, with the protocol for your product or controller type
and, on P300 and KW, a `setup_probe:` list. After the identification the hub
reads the datapoints Vitosoft's display rules test (the system scheme at
`0x7700`, heating circuits, solar, extensions) and adds their bytes to the
link (`&pl=` the list, `&pv=` the values; a link too long for one log line
continues on numbered `Setup values n/m:` lines, which the finder's paste field
joins). The editor opened from there shows what it read, hides the entities
Vitosoft hides for that setup, names the rule behind each, and lets you set a
fact by hand. Every filter in effect is listed above the table.
The setup firmware also sends the whole link to Home Assistant as a
notification (`on_finder_link:` with `homeassistant.action`), and its *Send
finder link* button sends it again. Home Assistant runs device actions only
with *Allow the device to perform Home Assistant actions* ticked in the
device's ESPHome integration options; the notification is then in the
Notifications panel. Its *Finder link* sensor holds the link to copy; a link
longer than Home Assistant's 255 characters (the heat-pump lists) is in the
device log only.

**Trim the catalog before you flash it.** The hub polls every entity in the
YAML. `disabled_by_default: true` only hides an entity in Home Assistant; the
ESP still reads it every cycle and holds it in RAM. A full catalog is hundreds
of entities (`vscotho1_72.yaml`: 784, 770 of them hidden; the largest: 2,348),
which at 4800 baud stretches a poll cycle to minutes and can exhaust an
ESP8266's heap. Keep only the entities you use: the
[catalog editor](https://soulsolistice.github.io/esphome_vitohome/editor.html),
which the finder links to, offers a starter set from Vitosoft's own overview of
the unit, or the measured temperatures where it has none (reads only), filters
by tag and burner-control chip and exports the selected entities as YAML. To
change a selection later, open its file there with **Load local YAML**: the
editor ticks it in its catalog. A file you changed by hand, or one from an older
catalog, opens as it is, and a button ticks its datapoints in today's catalog.

**Update a catalog you copied.** A catalog or selection next to your device's
YAML is a copy and keeps its old values. Open it in the editor with **Load local
YAML**, press **Tick them in today's catalog**, export and replace the file; what
you added to it by hand has to go in again. An entity whose name or platform
changed appears as a new one in Home Assistant. Do it for a copy from before
2026-12-23, when all catalogs were compared with Vitosoft's raw data. What it
corrected, among others:

- Heat pumps: limits and values ten times too high, such as the second
  compressor's hot gas and high pressure limits (a number offered 1000 to
  1400 °C instead of 100 to 140 °C) and the heating curve slope.
- English catalogs: procedures that delete stored data were live buttons. They
  are commented out in every language.
- Three heat-pump switches meant the opposite in German and in English, and
  some selects named another option for the same value.
- Values below zero that read as large positive ones, such as a CHP unit's
  outdoor temperature.
- German catalogs: some states were code words (`TEMP_OKAY`) where Vitosoft has
  a text (`Sensor ok`). An automation that compares such a state needs the new
  text.
- Solar yields and other sums per day or year: the running one is
  `total_increasing`, past ones have no state class. As `total`, Home Assistant
  counted each fall at midnight as a negative yield.
- Ecotronic and Vitotronic FO1: twelve durations in seconds were divided by 3600.
- Burner hours and time since the last maintenance (`LetzteBrennerWartung`,
  `LetzteIntervallWartung`) have no unit any more: Vitosoft converts these values
  in a way the export does not describe, so they are raw numbers, not hours or
  months.
- The catalog editor hid some burner-control datapoints, the fault code
  `(P01)` among them, although Vitosoft shows them for your chip. Look again for
  what you missed there.
- Vitotronic CC1x, CO1x and CM1x: `Sensor 7` is a temperature, not a text.
- The same three, the Vitotwin and some heat-pump values (valve and mixer
  positions, pump speeds): a sensor the unit reports as missing or broken is
  unknown, where it was a plausible number.
- English catalogs: settings of the second and third heating circuit were named
  like the first one's (`(C5) Flow - minimum limit A1M1` for `M2`) or without a
  circuit (`Flow temperature` for `M3`, `(F1) Screed function` for each), and some
  names had another coding's number. A few heat-pump settings now say what the
  German text says, such as `(7304)`, the hysteresis of the return temperature.
- English catalogs: the weekly programs have English names
  (`Switching times DHW A1M1 Monday`, before `Switching times A1M1 WW Monday`).
  On a few unit types the German names of programs changed as well.
- Names that repeat within a catalog say in words what sets them apart:
  `Level (RF subscriber 1)`, before `Level (RF_TeilnehmerInfo_1_Pegel)`. Where
  Vitosoft states no difference they give the address.
- Party and economy mode on ten Vitotronic types (such as KO2B and GW6B): the
  switches read their state from a register those units do not have.

## What you need

- ESPHome 2026.12.0 or newer. An older release stops at the import with a
  message that says so. On an ESP8266, entity names, log tags, select options
  and the `codes:`/`options:` tables are in flash instead of RAM, which leaves
  more heap for the catalog. On any board, OTA falls back to UDP over a lossy
  link, which helps with Wi-Fi in a boiler room.
- Home Assistant 2026.9.0 or newer, updated before an existing device gets
  ESPHome 2026.12. An older one removes and recreates all entities of the
  device, and helpers built on them delete themselves.
- An ESP32-class board. An ESP8266 works with a short selection.
- An Optolink read/write head, placed over the optical interface on the
  Viessmann unit and wired to the board's UART. See
  [JuergenLeber/home-assistant-optolink](https://github.com/JuergenLeber/home-assistant-optolink)
  for a nice example.
- A UART configured for **4800 baud, 8 data bits, even parity, 2 stop bits
  (8E2)**. `esphome config` rejects any other setting, except that the baud
  rate may sit in 4320-5280 for an old controller whose clock runs
  off-nominal: its ENQ (`0x05`) shows up in the frame log, but reads time out.

## Quick start

In the ESPHome Device Builder: the step-by-step guide from the setup
firmware to the final one, with screenshots, in
[English](docs/quickstart_en.md) and [German](docs/quickstart_de.md).

By hand: add the component, configure the UART and the hub, and add a
datapoint. Pin selection is board-specific; configure Wi-Fi/Ethernet, `api`
and `ota` as you would for any ESPHome device.

```yaml
external_components:
  - source:
      type: git
      url: https://github.com/SoulSolistice/esphome_vitohome
      ref: main
    components: [vitohome]

# 4800 8E2. Adjust the pins for your board.
uart:
  - id: uart_optolink
    rx_pin: GPIO05
    tx_pin: GPIO02
    baud_rate: 4800
    data_bits: 8
    parity: EVEN
    stop_bits: 2

vitohome:
  id: vito
  uart_id: uart_optolink
  protocol: P300            # also KW (VS1), confirmed; GWG: see docs/gwg_protocol.md
  update_interval: 60s      # base poll tick
  # identify_device: false  # default true: log the device id (0xF8..0xFB) and
  #                         # burner-control chip (0x7650) once at boot
  # setup_probe:            # P300/KW: after the identification, read what
  #   - device: 0x20CB      # Vitosoft's display rules test and log it in the
  #     list: 20CB-2ffdf5   # finder link. The finder's setup firmware writes
  #     reads: ["7700/1"]   # it from example/catalogs/probes.json.
  # on_finder_link:         # runs with `url`, the finder link with the setup
  #   - logger.log:         # values, once the identification and the probe
  #       format: "%s"      # are done. A `type: finder_link` button, or
  #       args: [url.c_str()]  # id(vito).send_finder_link(), runs it again
  # time_id: my_time       # optional: sync the device clock from a time source
  # time_sync:
  #   clock_address: 0x088E # device clock datapoint. NOT constant across
  #                         # Viessmann devices: 0x088E is NRF/Vitotronic (the
  #                         # default); WPR heat-pump controllers (Vitocal:
  #                         # V200WO1A, VBC700_*, VBC702_*, CU401B_*) use
  #                         # 0x08E0. Wrong address = a blind BCD write to a
  #                         # datapoint that isn't the clock, so check yours.
  #                         # Not supported under protocol: GWG (its clock is
  #                         # three 1-byte registers, a different shape) —
  #                         # rejected at config time.
  # raw_access: standard    # `unrestricted`: queue_raw_op() sends any telegram
  #                         # of any layer (reverse engineering; needs
  #                         # raw_queue_size). unsafe_raw_writes: true adds
  #                         # the ones that may change the controller (EEPROM
  #                         # / physical writes, GFA_WRITE, a GWG EEPROM pair
  #                         # as given, unnamed codes with payload, open GWG
  #                         # frames). Both off by default.
  # raw_queue_size: 0       # scan-console lane slots (~52 B each, reserved once
  #                         # at boot). Default 0: the scan console is a debug
  #                         # tool, so it is opt-in and costs nothing unless
  #                         # used. Set it only if you call queue_raw_read /
  #                         # queue_raw_write or use a scan_result text_sensor:
  #                         # 1–2 for one-off reads, 256 for RANGE SWEEPS
  #                         # (~10 KiB — see example/vitohome-scanner-raw.yaml).
  #                         # Time sync does NOT use this lane.
  # link_timing:            # The link's pauses. KW's defaults are the ones
  #   enq_to_send: 20ms     # a VScotHO1_72 answers best (after its ENQ
  #   answer_to_next: 25ms  # before the 01, max 100ms; after an answer
  #                         # before the next telegram, max 400ms). P300
  #                         # has both (the first on the KW detour, the
  #                         # second after our ACK) and enq_to_sync (its ENQ
  #                         # -> our 16 00 00, max 100ms) and frame_to_ack
  #                         # (its answer -> our ACK, max 400ms). GWG has
  #                         # enq_to_send and ack_to_telegram (our 01 -> the
  #                         # rest, max 100ms). P300 and GWG default to 0:
  #                         # the pacing without them. Any other value is a
  #                         # diagnostic setting, logged as a warning at
  #                         # boot; set_link_timing() changes them live.
  # recorder:               # The last bytes on the line and every result, in
  #   size: 512             # RAM with µs times (8 B an entry; default 256 on
  #   freeze_on: timeout    # ESP8266, 512 elsewhere). It freezes `after:`
  #   after: 128            # entries (default a quarter) past the first
  #                         # timeout, error or retry (a telegram met by
  #                         # silence that goes out again), or only on a
  #                         # dump (`manual`). dump_on_freeze: true dumps
  #                         # each frozen ring at once, for unattended runs,
  #                         # once an API client is connected.
  #   persist: false        # true: the ring in RTC memory (ESP32 but C2/C61,
  #                         # at most 512 entries), kept across a restart but
  #                         # not a power loss and dumped once at the next
  #                         # boot, when an API client connects.
  #                         # The link's states and events are in it too.
  #                         # A `type: recorder_dump` button, or
  #                         # id(vito).recorder_dump(), writes it to the log
  #                         # (tag vitohome.recorder) and re-arms it. Not
  #                         # compiled in without the block.

sensor:
  - platform: vitohome
    name: "Outside temperature"
    address: 0x5525
    length: 2
    converter: div10        # signed, divide by 10
    unit_of_measurement: "°C"
    device_class: temperature
    state_class: measurement
    accuracy_decimals: 1
```

This starting config is deliberately **read-only** — one sensor, no writable
entities. That is the right way to begin: confirm the link comes up and that a
datapoint you can verify against the front panel reads correctly, before adding
anything that writes.

The `converter:` above is one preset among several. For the full set of
converters, the options each platform (`sensor`, `binary_sensor`,
`text_sensor`, `number`, `select`, `switch`) accepts, and how a raw Optolink payload
becomes an entity state, see [`docs/converters.md`](docs/converters.md) — the
reference for authoring a datapoint by hand or reading a generated one.

For a full device, generate a package rather than writing every datapoint by
hand — see [`scripts/README.md`](scripts/README.md). The
[`example/`](example/) directory has complete configurations you can start
from.

## How it works

- The Optolink engine (`components/vitohome/optolink_*.h`) implements the
  framing for the configured protocol (P300/VS2, KW/VS1 or GWG) and serves as
  the wire/transport layer.
- The component decodes and encodes raw payloads itself in `decode.h`,
  reading into a 64-bit integer, scaling in `double`, and narrowing to float
  only at the ESPHome state boundary. See
  [`docs/converters.md`](docs/converters.md).
- Per-device datapoint definitions come from Viessmann's Vitosoft data, turned
  into an ESPHome package by `scripts/gen_catalog.py`.
- The hub reads the device identification at boot and logs the device tuple
  and the catalog-finder link, on every protocol, so you can confirm which unit
  you are talking to (`identify_device: false` turns it off).

## Reading and writing

This component can write to a heating controller. Read the warning at the top
of this README ("Read this before writing to your controller") first — in
particular, that a datapoint's *name* is not evidence of what its address does,
and that repeated writes may be wearing an EEPROM cell.

Beyond that, treat configuration with care:

- Always run `esphome config`, then `esphome compile` / `run`, before relying
  on a value. Schema validation does not run code generation, and code
  generation does not run on the device.
- Not every address answers on every firmware. A datapoint that validates and
  compiles may still not respond on your unit.
- Prove a writable datapoint by reading it first. Poll it, change the setting
  at the front panel, and confirm the value tracks — that is the cheapest
  evidence that the address and its scaling are what you think, and it costs
  nothing but a poll cycle.

### GWG only: `access:`

Under `protocol: GWG`, an entity may set `access:` to pick the telegram TYPE
byte. GWG's address space is per access mode, so this is not optional detail:
in Viessmann's own tables, address `0x01` is five different datapoints across
four modes. One mode drives both the entity's reads and its writes.

```yaml
sensor:
  - platform: vitohome
    name: "GWG ident"
    address: 0xF8
    byte_length: 2
    access: virtual        # default: physical
```

Accepted values: `physical` (default), `virtual`, `eeprom`, `xram`, `port`,
`be`, `kmbus_ram`, `kmbus_eeprom`, on `sensor`, `binary_sensor`, `text_sensor`,
`number`, `select`, `switch`, `text` and `climate`. Setting it under any other
protocol is a config error. The two `kmbus_*` modes are read-only — they have
no write telegram type — and writes in them are refused.

**On a writable entity `access:` is required, not optional.** Across all 22
Vitosoft GWG device tokens the writable datapoints are `EEPROM_WRITE` (1082)
and `BE_WRITE` (280) — and *zero* `PHYSICAL_WRITE`. So an omitted mode would
emit a write telegram (`0xC8`) that matches no documented GWG datapoint, at an
address whose meaning is mode-dependent: a silent write to something other than
what you intended. There is no safe default to fall back on, so `esphome config`
rejects it. A generated catalog always carries the right value, so this only
affects hand-written configs.

On a **read-only** entity an omitted `access:` is a warning rather than an
error: Vitosoft emits rows with a blank `FCRead`, and blank legitimately means
physical, so demanding an explicit `access: physical` on those would be
ceremony. The warning names the entity and the assumption, because if physical
is the wrong mode the entity publishes a plausible-looking value read from the
wrong register.

`climate` is the one platform with two datapoints, and they are separate
registers, so each carries its own mode: the top-level `access:` applies to the
setpoint channel (`target_address`), and `operating_mode.access:` to the
Betriebsart channel. Both channels read *and* write, so a `kmbus_*` mode is
rejected on either.

```yaml
climate:
  - platform: vitohome
    name: "Heizkreis 1"
    target_address: 0x06
    access: eeprom              # setpoint channel
    operating_mode:
      address: 0x23
      access: be                # Betriebsart channel — independent of above
      presets:
        - {name: "Normal",  write: 0x04, read: [0x02], mode: heat}
        - {name: "Standby", write: 0x00, read: [0x05], mode: "off"}
```

Note only GWG **EEPROM writes are confirmed on hardware** (one unit, written
and read back intact); `be` writes and the other write types are not. See
[`docs/gwg_protocol.md`](docs/gwg_protocol.md#quirks).

You normally will not write these by hand: `scripts/gen_catalog.py` reads the
access mode out of Vitosoft's own `FCRead` field and emits `access:` on every
entity when generating for a `GWG_*` device token.

The TYPE bytes come from the openv wiki's `Protokoll-GWG` table, and all but
`kmbus_ram` (`0x33`) are corroborated twice over — by vcontrold's GWG macros and
by Vitosoft. On the units reported so far, `physical`, `virtual`, `eeprom`,
`xram` and `port` answer; `be` answers `0xFF` everywhere and `kmbus_eeprom` not
at all, so the generated catalogs leave the `kmbus_eeprom` datapoints out.
What each mode did on which unit, and what is still open, is in
[`docs/gwg_protocol.md`](docs/gwg_protocol.md). The full TYPE-byte table and
the reasoning are in
[`docs/gwg_protocol.md`](docs/gwg_protocol.md#access-modes).

### A value in several cells: `parts:`

Some values sit in more than one cell, such as the GWG burner hours: hundreds
at EEPROM `0x18`, units at `0x17`. Two entities would read the cells at
different times, and a carry between the reads shows a wrong value (94|99 to
95|00 reads as 9400 or 9599). A sensor with `parts:` reads them together:

```yaml
sensor:
  - platform: vitohome
    name: "Brennerstunden"
    access: eeprom
    parts:
      - {address: 0x18, factor: 100}   # most significant first
      - {address: 0x17}                # factor 1, length 1 by default
    unit_of_measurement: "h"
    device_class: duration
    state_class: total_increasing
    update_interval: 600s
```

The sensor reads every part, then the parts but the last once more, and
publishes the sum of value × factor only when both reads agree. On a mismatch
it starts again, at most three times. A part must be below the factor of the
part above it (units 0-99 here), or the read counts as failed. Two to four
parts of one to four bytes each, unsigned, all in the sensor's `access:`
mode (`rpc` excepted). Each part after the first is one more entry in the
hub's read queue.

The GWG catalogs carry this sensor as `vitohome_burner_hours`. The
controller counts to 9999 h and starts again at 0; once yours has, add
`filters: [offset: 10000]` for the total.

### P300 only: `access: rpc`

Under `protocol: P300`, `access: rpc` reads a datapoint as a **remote procedure
call** (function code `0x07`) instead of a plain read. A call may carry a
parameter, `prefix:` -- Vitosoft's `PrefixRead`, typically the index of one entry
in a list the controller keeps behind a single address -- so several entities
can share an address and differ only in their prefix. A call without a
parameter simply leaves `prefix:` out:

```yaml
sensor:
  - platform: vitohome
    name: "LON participant 0"
    address: 0xA010
    access: rpc
    prefix: [0x00]          # 1..4 bytes; a single value is fine too
    length: 6               # the entry the controller answers with
    byte_offset: 3
    byte_length: 2
  - platform: vitohome
    name: "Ist-Kesselfolge"   # a cascade controller; no parameter
    address: 0xA104
    access: rpc
    length: 4
```

Accepted on `sensor`, `binary_sensor` and `text_sensor` only. Vitosoft also
marks *procedures* `Remote_Procedure_Call` -- resetting a circuit's parameters,
clearing the fault history -- and nothing on the wire tells a procedure from a
reading: polling a procedure's address runs it, every cycle. So `access: rpc`
belongs on an address the catalog calls a reading, which is what the generator
emits. `length:` and `byte_offset:` mean what they mean for a read; they are not
sent. KW and GWG have no such telegram, so `esphome config` rejects it there.

A procedure is a **`button` of `type: action`**: each press is one call, with
the procedure's parameter where it takes one. It is never polled and never read
back -- reading a procedure would run it again -- and once the controller
acknowledges, every value is re-read so the effect shows up:

```yaml
button:
  - platform: vitohome
    type: action
    name: "Fehlerhistorie Löschen"
    address: 0xA029
    access: rpc
    disabled_by_default: true
```

`scripts/gen_catalog.py` emits `access: rpc` (and `prefix:` where there is one)
for the remote procedure readings in Vitosoft's data. The unit's own readings --
a cascade controller's boiler sequence, an M-Bus module's state -- are in the
default profile. The LON-bound ones (the LON participant list, a Vitocom's LON
identity, LON inputs read by procedure) are answered without a LON module too,
but then hold only the unit's own defaults, so they are in `--profile full` only.
Confirmed on a VScotHO1_72: the unit answers remote procedure calls, and its
participant list reads its own default number and empty slots.

It also emits every **procedure** as an action button, in the default profile
too. A press **runs** the procedure on the controller, at once and without
asking, so every button is `disabled_by_default` under a warning comment. The
ones that cannot be undone -- clear the fault history or a list, reset a
circuit's operating parameters, **reset all codings to the delivery state** --
are emitted **commented out**: to use one, uncomment it. The rest (a boiler
sequence step, Wink, a restart) are live. A procedure that needs a value (a
setter) is not a button and is not emitted.

Every catalog entity that writes the controller (`number`, `select`, `switch`,
`text`, and the action buttons) carries `entity_category: config`, so Home
Assistant lists it under the device's configuration rather than as a primary
control. From a lambda, `queue_raw_rpc(address,
parameter)` calls any procedure directly.

A heat pump's **fault history** is a remote procedure array: thirty records
behind one procedure at `0xA801`, each one call with the record index as its
parameter. The generator fans it out like the Vitotronic archive -- "Letzter
Fehler (WPR)" enabled, the other 29 records disabled -- as raw hex until the
record layout is decoded. Details and the one open wire question are in
[`docs/p300_protocol.md`](docs/p300_protocol.md#remote-procedure-calls-access-rpc).

### KW and P300: `access: gfa` (burner control)

Gas condensing boilers (Vitodens, Vitopend, Vitoplus, Vitosorp, Vitovalor and
their relatives) have a second controller behind the Vitotronic: the **burner
control** (Gasfeuerungsautomat, GFA). It has its own address space, and
`access: gfa` reads a datapoint there with the KW telegram `0x6B` instead of
the read's `0xF7`. Vitosoft
marks these datapoints `GFA_READ`: fan speed (actual and setpoint), ionisation
current, gas-valve drive, flame-formation time, burner phase and status, the
burner control's own fault details, calibration counters, software version and
coding plug. None of them exists in the Vitotronic's own address space.

```yaml
sensor:
  - platform: vitohome
    name: "Gebläse Drehzahl Ist"   # P06, raw x 30 rpm
    address: 0x4006               # P-parameter n sits at 0x4000 + n
    length: 1
    access: gfa
    filters:
      - multiply: 30
    unit_of_measurement: "rpm"
text_sensor:
  - platform: vitohome
    type: enum
    name: "Feuerungsautomat Chip"  # P80; the Vitotronic mirrors it at 0x7650
    address: 0x4050
    length: 1
    access: gfa
    options:
      0x24: "NEC"
```

The same address in the Vitotronic's own space is a different datapoint: on the
reference unit `0x4050` reads `FF` there and the chip byte `0x24` with
`access: gfa`. Vitosoft defines no GFA write, so `access: gfa` is accepted on
`sensor`, `binary_sensor` and `text_sensor` only; GWG has no such telegram, so
`esphome config` rejects it there. A few parameters mean different things on
different burner-control chips (the chip is the byte the hub logs at boot,
`GFA=0x..`), so check the chip before trusting a scale. **Hardware-confirmed
over KW** (VScotHO1_72, chip `0x24`, 2026-10-26). From a lambda,
`queue_raw_gfa_read(address, length)` reads one directly.

**Under P300** the controller refuses `0x6B` as a function code (an error
frame, code `05`; same unit, 2026-10-27), so the hub drops the link to KW for
it: EOT, the controller's ENQ, `01 6B <addr> <len>`, the answer, then P300 is
re-established (EOT, ENQ, `16 00 00`). GFA reads that are due together share
one detour -- the hub takes them back to back -- but each detour costs up to
two ENQ waits, about 2 s each, during which nothing else is read. Give GFA
datapoints long update intervals under P300, or run the hub on KW. Confirmed
on the same unit (2026-10-27): 4.4 s per detour. Vitosoft takes the same
route; Vitosoft's GFA function code `0xC9` (201) is refused under P300 too.

The generated catalogs carry them with `access: gfa` and a `# vito: gfa=20,24`
line naming the chips Vitosoft lists each one for; where a parameter decodes
differently per chip, each reading is its own entity. In the catalog editor,
pick your chip under *Burner-control chip* (the finder's link presets it) and
the other chips' burner-control datapoints are hidden. Details in
[`docs/kw_protocol.md`](docs/kw_protocol.md#burner-control-reads-access-gfa).

## Development

- Python unit tests live in [`tests/unit/`](tests/unit/) (run with `pytest`).
- A host-side C++ harness covers the decode logic and VS2 transactions without
  hardware; see [`tests/native/README.md`](tests/native/README.md).
- `bash scripts/clang_tidy.sh` runs clang-tidy over the engine and the hub
  headers that build without ESPHome; the checks are in
  [`.clang-tidy`](.clang-tidy).
- `bash scripts/compile_check.sh tests/<config>.yaml` builds one test config
  and fails on any compiler warning in the component, as CI does.
- A live `esphome compile` / `run` on the target board is the final check for
  any change.

## License and credits

vitohome is licensed under the GNU General Public License v3.0 (see
[`LICENSE`](LICENSE)). It builds on VitoWiFi, InsideViessmannVitosoft and
openv/vcontrold — see [`NOTICE.md`](NOTICE.md).

This work would not have been possible without the "prior art" that was
and is truly foundational. Many thanks to all of it.
