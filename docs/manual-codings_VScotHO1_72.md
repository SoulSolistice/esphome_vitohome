# Service manual codings vs. the address sweep (VScotHO1_72)

The service manual (Vitodens 300-W Typ B3HA, 2014, 5459 996, section
"Codierung 2") lists 136 coding addresses. This compares each one with what the
reference unit (`0x20CB` HW `0x03` SW `0x51`) answered in an address sweep over
P300 on 2026-11-30: 1-byte reads, where an unserved address is refused with
error `01`.

A coding's Optolink address is its group's page plus the coding number
([p300_protocol.md, Coding addresses](p300_protocol.md#coding-addresses)).
The sweep confirms it here: Kessel 04 reads 2 at `0x5704`, Kessel 10 reads 50
at `0x5710` and Allgemein 6E reads 50 at `0x776E`, each the manual's default.

On this unit:
- Coding 11 (the access code for the combustion parameters) is not stored:
  `0x7711` is refused, and the manual says the display shows "11:0" again
  after it is set.
- The unit has no SM1: every `0xCFxx` address answers `FF`. The catalog
  carries both SM1 layouts that Vitosoft links to this device: codings 23–28
  at `0xCF16`–`0xCF1B` (the older layout, 20–28 at `0xCF13`–`0xCF1B`) and
  20–28 at `0xCF20`–`0xCF28` (the newer one). The sweep cannot tell which one
  applies.
- `0x7782` is the gas type (coding 82, 0 = natural gas), where V050HK1M has
  "Sommerzeit Monat". A definition from another device is only used when its
  meaning matches the manual.

119 of the 136 codings are in the catalog. The other 17 are below.

## The 17 manual codings missing from the catalog

| Coding | Address | Read | Manual default | Manual meaning | Vitosoft elsewhere | Verdict |
|---|---|---|---|---|---|---|
| 11 | `0x7711` | refused | ≠9 | access code, not stored | – | not a datapoint |
| 4b | `0x774B` | 0 | 0 | function of input lH: 0 none, 1 external demand, 2 external block | VScotHO1_200: 0 room thermostat, 1 external demand, 2 external block | **added** (options 1 and 2 match; option 0 differs) |
| 6E | `0x776E` | 50 | 50 | outdoor temperature correction, 50 = none | NRx_K6E offset outdoor temperature | **added** |
| 82 | `0x7782` | 0 | 0 | gas type: 0 natural gas, 1 LPG | other devices: summer-time month | value matches; Vitosoft meaning does not |
| 86 | `0x7786` | 0 | 0 | "nicht verstellen" | other devices: winter-time week | value matches |
| 87 | `0x7787` | 0 | 10 | "nicht verstellen" | other devices: winter-time day | **value differs** |
| 94 | `0x7794` | 0 | 0 | OpenTherm extension: 0 none, 1 present | other devices: switching module | value matches; Vitosoft meaning does not |
| 99 | `0x7799` | 0 | 0 | "nicht verstellen" | other devices: external mixer close | value matches |
| 9A | `0x779A` | 0 | 0 | "nicht verstellen" | other devices: external mixer open | value matches |
| 04 | `0x5704` | 2 | 2 | burner minimum pause time, load dependent | other devices: boiler hysteresis 0/1/2 | value matches; Vitosoft meaning does not |
| 0d | `0x570D` | 0 | 0 | "nicht verstellen" | VScotHO1_200: emergency function | value matches |
| 0E | `0x570E` | 0 | 0 | "nicht verstellen" | VScotHO1_200: system maximum pressure | value matches |
| 10 | `0x5710` | 50 | 50 | burner switch-off threshold, 5–255 | other devices: activation integral | value matches; Vitosoft meaning does not |
| 13 | `0x5713` | 0 | 1 | "nicht verstellen" | other devices: switching differential | **value differs** |
| 14 | `0x5714` | 0 | 1 | "nicht verstellen" | other devices: minimum burner run time | **value differs** |
| 15 | `0x5715` | 0 | 1 | "nicht verstellen" | other devices: burner actuator run time | **value differs** |
| A8 | `0x27A8` / `0x37A8` / `0x47A8` | 1 / 1 / 1 | 1 | mixer circuit's demand drives the internal pump | KA8 for HK2 and HK3 only | catalog is right: A8 applies to mixer circuits, so HK1 has none |

4b and 6E are in the catalog as findings (`scripts/vitocatalog/confirmed.toml`),
read-only. The others stay out: either no Vitosoft definition has the manual's
meaning, or the value differs from the manual's default.

## The sweep's unknown addresses

The sweep got answers at 173 addresses that no Vitosoft device defines. The
manual explains only `0x27A8` (coding A8, above). Two groups more are on
coding pages but not in the manual:
- `0x37F5`–`F7` and `0x47F5`–`F7` (and `0x27F5`–`F7`, which only other
  devices define) read 12, 25, 25. On other devices these are pump overrun
  and pump modes at constant regulation.
- `0x777D` reads 0.

The rest are on pages 0x88, 0x55, 0x0C, 0x76, 0x0A, 0x79, 0xC0 and 0xC1.
Those pages hold no codings, so the manual cannot explain them.

The manual lists only the codings an installer may set. The sweep also
answered at hidden codings that are not in the manual, for example `0x5707`,
`0x5708` (60), `0x5741`–`0x5748`, `0x7783`–`0x7785`, `0x7789` and `0x7792`.
These stay unexplained.
