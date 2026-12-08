# Service manual codings vs. the EEPROM (GWG, Vitodens 200 WB2)

The service manual (Vitodens 200 Typ WB2, 4 bis 32 kW, 5681 389, 2/2001)
lists the codings of two panels for the VR20 controller: the BES
("Standard-Bedieneinheit", coding levels 1 and 2, pages 57-62) and the
Comfortrol (the menu-driven panel Vitosoft calls BEM, pages 70-75). This
compares each coding with the `eeprom` cells of #35's unit (`0x2053` HW `0x01`
SW `0x1E`, BES): a dump of all 64 cells on 2026-11-30, identical with the BES,
without a panel and with a BEM, and an earlier dump from January 2026. A
second unit (SW `0x2B`, served by the `_21` rows) read the same at `0x1B` and
`0x24` in an address sweep on 2026-12-02.

The cell of a coding comes from the Vitosoft rows of `GWG_VBES_03` and
`GWG_VBEM_03`, the revisions SW `0x1E` resolves to; `_36` where noted. How a
coding maps onto a cell: [gwg_protocol.md, Coding
addresses](gwg_protocol.md#coding-addresses). Masks are in the catalog's
notation (`0x80` the top bit).

On this unit:
- 23 of the 24 BES level-1 codings with a cell read the manual's default or the
  value the manual says the controller sets itself. So do 6 of the 10 level-2
  codings with a cell and 34 of the 44 Comfortrol codings with a cell.
- The bit codings confirm the bit order: BES 10-17 at `0x05` and 20-24, 27 at
  `0x06` read all their defaults with coding x0 at `0x01` up to x7 at `0x80`.
  Read the other way round, (10) and (17) would both differ.
- The controller keeps both panels' sets, and the 15 settings stored in both
  agree (see [gwg_protocol.md](gwg_protocol.md#coding-addresses)).
- The summer-/winter-time codings (BES 47, 50-55, Comfortrol 0C7, 0C9-0D4)
  are in no cell: their defaults 3, 5, 7, 10, 5, 7 occur in no run of cells.
  The panel presumably keeps them, as it keeps the clock.

## BES, coding level 1

Two decimal digits, `04:01`.

| Coding | Manual default | Cell | Read | Verdict |
|---|---|---|---|---|
| 02 | 00 (do not change) | `0x03` `0xF0` | 8 | **value differs**; Vitosoft: RS gain |
| 03 | 00 (boiler) / 05 (combi) | `0x04` `0x0F` | 2 | set by the controller when a cylinder sensor is fitted (manual footnote) |
| 04 | 00 | `0x04` `0xF0` | 1 | set by the controller with DHW (manual footnote); the unit's scheme |
| 05 | 08 (75 °C) | `0x01` `0x0F` | 8 | default |
| 06 | 10 (85 °C) | `0x01` `0xF0` | 10 | default |
| 07 | 01 (8 K) | `0x02` `0x0F` | 1 | default |
| 08 | 09 (slope 1.4) | `0x02` `0xF0` | 9 | default |
| 10-17 | 1 1 1 0 0 1 1 0 | `0x05` `0x01`-`0x80` | 1 1 1 0 0 1 1 0 | default, all eight |
| 20-24 | 0 0 0 0 1 | `0x06` `0x01`-`0x10` | 0 0 0 0 1 | default |
| 25, 26 | 0, 0 | `0x06` `0x20`, `0x40` by position | 0, 0 | no Vitosoft row; value matches |
| 27 | 00 | `0x06` `0x80` | 0 | default |
| 30 | 00 | `0x07` `0x01` | 0 | default |
| 31 | 00 | `0x07` `0x02` by position | 1 | no Vitosoft row; **value differs** |
| 32/33 | 01 / 00 | `0x07` `0x0C` | 1 | default (field value 1 = 32:01, 33:00) |
| 34 | 01 | `0x07` `0x10` by position | 0 | no Vitosoft row; **value differs** |
| 35 | 00 | `0x07` `0x20` | 0 | default |

No cell: 00, 01 and 40-45 (do not change, or the display choice), 46 (the date
lock, see [Date locks](#date-locks)), 47 and 50-55 (summer/winter time).

## BES, coding level 2

Three decimal digits, `102:075`. Unlisted addresses show 255 on the panel. The
manual's level-1 41-46 are not these level-2 042-046.

| Coding | Manual default | Cell | Read | Verdict |
|---|---|---|---|---|
| 038 | 040 | `0x0E` | 20 | differs; the Comfortrol's default for 038 is 020 |
| 042 | 075 | `0x1C` (VBEM rows only) | 75 | default; a finding on the VBES catalogs |
| 044 | 020 | `0x19` | 30 | differs (installer setting) |
| 045 | 065 | `0x0C` | 100 | differs (set from the manual's pump table) |
| 046 | 045 | `0x0D` | 45 | default; a finding on the VBES catalogs |
| 100 | 020 | `0x1D` | 20 | default |
| 102 | 075 | `0x1B` (`_36` rows only) | 75 | default; a finding on the `_03` and `_21` catalogs |
| 107 | 060 | `0x11` | 60 | default |
| 108 | 000, range 0-7 | `0x24` (`_03`, `_21` rows) | 98 | **not 108**: 98 is outside its range; dropped from the `_03` and `_21` catalogs |
| 109 | 098 | `0x24` (`_36` rows) | 98 | default; a finding on the `_03` and `_21` catalogs |
| 125 | 000 | none | – | not located |

## Comfortrol (BEM)

Three hex digits, `0A2:075`.

| Coding | Manual default | Cell | Read | Verdict |
|---|---|---|---|---|
| 000 | 000 | `0x08` `0xF0` | 1 | set by the controller with DHW; equals BES 04 |
| 003 | 001 | `0x09` `0x04` | 1 | default |
| 004 | 000 | `0x09` `0x08` | 0 | default |
| 005 | 001 | `0x09` `0x10` | 1 | default |
| 006 | 001 | `0x0A` `0x10` | 1 | default |
| 007 | 000 | `0x08` `0x01` | 0 | default |
| 008 | 000 | `0x09` `0x01` | 0 | default |
| 009 | 000 | `0x09` `0x02` | 0 | default |
| 010 | 000 (do not change) | `0x09` `0x20` | 1 | **value differs**; Vitosoft: pressure sensor, which the unit has; a finding on the VBES catalogs |
| 011 | 000 | `0x0A` `0x02` | 0 | default |
| 013 | 001 | `0x05` `0x01` | 1 | default; Vitosoft puts it on BES 10's bit |
| 014 | 000 | `0x0A` `0x08` | 0 | default |
| 015 | 001 (do not change) | `0x0A` `0x04` | 0 | **value differs**; `0x0A` `0x01` reads 1 and has no row |
| 017 | 001 | `0x08` `0x04` | 1 | default |
| 018 | 000 | `0x08` `0x08` | 0 | default |
| 019, 020 | 000, 000 | `0x13` `0x30` (both rows) | 0 | default |
| 027 | 000 | `0x0A` `0x20` | 0 | default |
| 028 | 000 | `0x0A` `0x40` | 0 | default |
| 029 | 001 | `0x0A` `0x80` | 1 | default |
| 033 | 000 | `0x14` `0x0C` | 0 | default |
| 038 | 020 | `0x0E` | 20 | default |
| 042 | 075 | `0x1C` | 75 | default |
| 044 | 020 | `0x19` | 30 | differs (installer setting) |
| 045 | 065 | `0x0C` | 100 | differs (pump table) |
| 046 | 045 | `0x0D` | 45 | default |
| 049 | counter | `0x18` | 0 | burner hours, hundreds |
| 050 | counter | `0x17` | 29 | burner hours, units |
| 055 | 040 (do not change) | `0x16` | 40 | default; Vitosoft: room temperature correction |
| 085, 086 | 032, 032 | `0x1F`, `0x20` | 32, 32 | default |
| 088, 089 | 007, 008 | `0x1E` `0x0F`, `0xF0` | 7, 8 | default |
| 099 | 000 | `0x09` `0x80` | 0 | default |
| 0A0 | 020 | `0x1D` | 20 | default |
| 0A1 | 006 (do not change) | `0x1A` | 0 | **value differs** |
| 0A2 | 075 | `0x1B` (`_36`) | 75 | default |
| 0A7 | 060 | `0x11` | 60 | default |
| 0A8 | 000, range 0-7 | `0x24` (`_03`, `_21`) | 98 | **not 0A8** |
| 0A9 | 098 | `0x24` (`_36`) | 98 | default |
| 0B4 | none given | `0x23` | 40 | – |
| 0B8 | 000 | `0x21` `0xF0` | 2 | set by the controller with a sensor; equals BES 03 |
| 0C1 | 011 | `0x15` `0x0F` | 11 | default |
| 0C2 | 008 | `0x15` `0x1E` (Vitosoft) | 5 | **Vitosoft's bits are wrong**: `0x1E` overlaps 0C1's `0x0F`; the high nibble `0xF0` reads 8, the default; a finding on every GWG catalog |

No cell: 001, 012, 016, 034, 036, 048 and 0A3-0A6 (do not change), 047 (the
cylinder temperature, display only), 0B2 and 0B3 (the fault memory), 0C5, and
0C6-0D7 (summer/winter time, display, external program switching).

## Date locks

Both panels lock date changes by a coding:

| Panel | Coding | Values |
|---|---|---|
| BES | 46 | 01 (factory) date change locked, 00 allowed |
| Comfortrol | 0C7 | 003 (factory) automatic summer/winter time, radio clock module detected; 000 manual switching, date change locked; 001 automatic; 002 manual switching, date change allowed |

The WB2 and WB3 manuals list BES 46 only as "nicht verstellen". Its meaning is
from the Vitotec service handbook as quoted in the Viessmann community thread
"vitodens 100: Bedeutung der Codieradresse 46" (2016-02-14), on a 1999
Vitodens 100 with a VR20. Neither manual says how the BES, which has buttons
for the time and the weekday only, takes a date.

Neither coding has an `eeprom` cell, and the panel's `be` range, its clock
included, reads `0xFF` on every unit tried. The locks act on the panel's
buttons; no coding is known to open an address range over Optolink.

A community vcontrold config ("Optolink GWG Protokoll", 2025) labels `physical`
`0xC7` as the start of winter time, value 53. The factory-Comfortrol unit reads
`0x35` (53) there on 2026-12-01; the month default is 10 (BES 53:10,
Comfortrol 0D2:010), so 53 is a value, not coding 53.

## What the catalogs make of it

Findings in `scripts/vitocatalog/confirmed.toml`:
- `GWG_VBEM_03`, `GWG_VBES_03`, `GWG_VWMS_03` and the same three `_21`: (A2⁄102) at `0x1B` and
  (A9⁄109) at `0x24` added from the `_36` rows, which list (109) at `0x24` and
  no (108); (108) at `0x24` dropped. The two are read-only: every value they
  rest on is a factory default. A change on the panel and a read of the cell
  proves them: set (102) to 74 and (109) to 97, read `0x1B` and `0x24`, set
  them back.
- Every VBES device: (42) at `0x1C` added from the VBEM rows, read-only for
  the same reason. A panel change of 042 to 74 and a read of `0x1C` proves it.
- Every VBES device: (10) at `0x09` `0x20` added from the VBEM rows,
  read-only. It marks a fitted water pressure sensor: #35 reads 1 and 1.3 bar;
  a SW `0x2B` unit without one reads `0x09` = `0x14` and pressure `0x0000`.
  Clearing it on a Comfortrol left the pressure reading unchanged, so it
  likely only enables the sensor's fault monitoring.
- Every GWG device: (C2⁄122) is the high nibble of `0x15`, not the export's
  bits `0x1E`, which overlap (C1⁄121).

Burner hours: total = 100 × (49) + (50), wrapping at 10,000 h. #35 read 94
and 28 in January, 0 and 29 in November: 9,428 h, then 10,029 h.

## Vitodens 300 WB3

The WB3 service manual (Vitodens 300 Typ WB3, 5681 268, 8/2000) names the
same VR 20 board and LGM 29 burner control, and its coding tables follow the
WB2's address by address. It differs in:
- the boiler limit: the electronic temperature limiter stops at 85 °C, and
  boiler water temperatures up to 85 °C may be set (WB2: 78 °C each);
- hot water: there is no combi variant, so coding 03 / 0B8 has no value 05;
- 0A9 (pump top speed for hot water) is missing from the Comfortrol list;
  the BES list carries it as 109;
- three fault causes:
  - 0A: "Luftdruckwächter nach Heimlauf nicht in Grundstellung" (WB2:
    "Grundniveau der Luftdruckschwelle in Warteposition nicht in Ordnung");
  - 07: the same cause as 08;
  - 95: the gas pressure switch (LPG only) or the water pressure switch has
    not closed (WB2: "Startverhinderung").

Both boilers identify the same, so they get the same catalogs. The fault texts
taken from the manuals (`scripts/vitocatalog/labels.toml`) are therefore worded
to hold for both.
