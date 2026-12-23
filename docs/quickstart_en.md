# Quick start with the ESPHome Device Builder

*Deutsche Fassung: [quickstart_de.md](quickstart_de.md)*

From a bare ESP board with an Optolink head to a firmware with your unit's
datapoints, in the ESPHome Device Builder. It covers what is particular to
vitohome and assumes you know your way around ESPHome and Home Assistant:
secrets, importing a YAML, flashing, adopting and copying files work as for
any device.

1. [Write the setup firmware](#1-write-the-setup-firmware)
2. [Follow the link to your catalog](#2-follow-the-link-to-your-catalog)
3. [Select the datapoints](#3-select-the-datapoints)
4. [Put the selection next to the device YAML](#4-put-the-selection-next-to-the-device-yaml)
5. [Build the final firmware](#5-build-the-final-firmware)

You need ESPHome 2026.12.0 or newer in the Builder; older versions stop with
a message that says so. Before you update an existing device from an older
ESPHome, update Home Assistant to 2026.9.0 or newer: an older one removes and
recreates all entities of the device.

## 1. Write the setup firmware

Open the catalog finder, <https://soulsolistice.github.io/esphome_vitohome/>.
Without an identification you start in **No identification yet? Write the
setup firmware**.

![The setup-firmware form in the finder](img/quickstart/finder-setup-wizard.png)

- **Your unit**: pick it from the list, or search for the product name from
  the boiler ("Vitodens 300") or the controller type from its type plate
  (HO1, KW2, ...). Several matches are fine: the firmware carries the setup
  reads of each and picks its own after the identification. Only an older gas
  wall unit with a BEM, BES or BT2 operating panel needs a click on **Mine is
  one of these**: it talks a protocol of its own. **I don't know** works too.
- **Protocol** comes from the unit. Most Vitotronic units from the
  HC1/HC2/HO1 generation on talk P300, older ones KW, the gas wall units with
  a VR20 control GWG.
- **ESP board** and the two **Optolink pins** the head is wired to. The
  Builder warns about strapping pins when it validates the file.

**Write the setup firmware**, then download the file and read the checklist
under it:

![The download and the checklist](img/quickstart/finder-setup-download.png)

The file uses four secrets: `wifi_ssid`, `wifi_password`, `wifi_ap_password`
(the recovery hotspot) and `esphome-api` (the API encryption key; the
[ESPHome API page](https://esphome.io/components/api/) generates one). Add
the missing ones, import the file, install it and adopt the device.

The Builder may show *No boards in the catalog match "${esp32_board}"*. Its
board list does not read substitutions; the build does, and works.

Then, so the firmware can send you the link of step 2: in the ESPHome
integration, **Configure** (the gear) on the device's entry, and tick **Allow
the device to perform Home Assistant actions** in **Options**. It is off by
default.

![Allow the device to perform Home Assistant actions](img/quickstart/ha-allow-actions-en.png)

## 2. Follow the link to your catalog

About a minute after boot the firmware has read the identification and the
values Vitosoft's display rules test: the system scheme, heating circuits,
solar, extensions. It sends the finder link as a notification, **Viessmann
setup**, to Home Assistant's notifications.

Missed it, or the option above was off? Press the device's **Send finder
link** button, or copy the link from its **Finder link** sensor. The device
log has it as well. A heat-pump link can exceed the sensor's 255 characters;
then only the log has it, on a `Find the matching datapoint catalog:` line
and numbered `Setup values n/m:` lines. Paste all of them into the finder's
**Log line from the hub** field.

**No link after 90 seconds?** The log says so: the unit talks another
protocol. Set `viessmann_protocol:` to the next one the finder names
(usually `KW` after `P300`) and install again.

When the link names one catalog, it opens the catalog editor right away.
Otherwise the finder stays and says why, for instance a software index
Vitosoft does not list:

![The finder with the link of a unit](img/quickstart/finder-match-en.png)

**Pick datapoints** goes on to step 3.

## 3. Select the datapoints

The editor shows every datapoint Vitosoft defines for your controller,
hundreds of them.

![The catalog editor with the setup panel](img/quickstart/editor-setup-en.png)

- **Setup** shows what the firmware read. With **Hide what this setup
  excludes** the editor hides what your unit doesn't have, such as a second
  heating circuit. **Settings of your heating** lets you check and correct the
  values.
- **Lang** picks German or English names. Home Assistant derives the entity
  IDs from them: switching later creates new entities. Ticks and edits stay
  when you switch in the editor.
- **Tick a starter set** ticks what Vitosoft reads for its own overview of the
  unit, or the measured temperatures where it has none, and nothing that writes. Go on from there: search, tick and untick
  rows. The tags are Vitosoft's own groups; click one, then **Tick these**, to
  take a whole group. **Undo** takes back the last change of many. On a small
  screen the tags, the setup and the language are behind **Filters and tools**.
- **Burner-control chip** is set when you come from the link. It names the
  companion with your unit's fault texts, see step 4.
- Names, limits and intervals can be edited in the table. A limit can only be
  narrowed.

![The starter set, ticked](img/quickstart/editor-select-en.png)

Keep the selection short. The firmware polls every entity in it, enabled in
Home Assistant or not, over a 4800-baud link; a full catalog stretches a poll
cycle to minutes and can run a small ESP out of memory.

Rows marked **writes** (`number`, `select`, `switch`, `text`, `climate`,
`water_heater`, `button`) change settings in the controller. Read the warning
at the top of the [README](../README.md) first.

With a `climate` in the selection, ESPHome warns that several presets map to
one mode, such as `heat`. That is expected: the warning names the preset a plain
"heat" from Home Assistant sets.

**Export Selected YAML** saves the selection as `vscotho1_72_selected.yaml`
(named after your catalog); **Preview / Copy YAML** shows the same text. To
change it later, open the file with **Load local YAML** (behind **Filters and
tools** on a small screen): the editor ticks it in its catalog. A file you
changed by hand opens as it is, with all you added.

![The exported selection](img/quickstart/editor-export-en.png)

## 4. Put the selection next to the device YAML

The selection goes in as a file next to the device's YAML. The Builder has no
file upload, so copy it with any app that writes to Home Assistant's
configuration: File editor, Studio Code Server, Samba share. Use a subfolder
of the Builder's folder (`esphome`): the Builder lists every YAML file
directly in its folder as a device, and a selection there shows up as a
broken one.

```text
esphome/
├── viessmann-optolink.yaml           your device
└── catalogs/
    └── vscotho1_72_selected.yaml     the selection
```

**Without another app**, paste the selection into the device YAML as an
inline package: under `packages:` → `catalog:`, indented by four spaces
(select it, press Tab twice). Its `sensor:`, `select:` and other lists merge
with the device's own. It validates like the include, but the device YAML
grows by hundreds of lines, and a new selection means replacing the block by
hand.

```yaml
packages:
  catalog:
    sensor:
      - platform: vitohome
        name: "Outside temperature"
        ...
```

**Burner-control fault texts.** If the selection holds faults of the burner
control (**GFA Fault 01** to **20**), the editor's **Fault texts for chip ...**
opens a companion with the texts of your chip, the same faults ticked. Export
it too and save it as `catalogs/gfa/chip_24.yaml`. It extends those entities:
leave it out without them, and export it again when you tick others.

## 5. Build the final firmware

The setup firmware ends with a commented `packages:` example. Replace it
with:

```yaml
packages:
  catalog: !include catalogs/vscotho1_72_selected.yaml
  # gfa: !include catalogs/gfa/chip_24.yaml   # with the fault history only
```

Validate and install it over the network. The setup parts may stay; the
notification then comes back after every restart. To stop that, delete the
`on_finder_link:` block under `vitohome:`; the **Finder link** sensor and the
**Send finder link** button work without it.

## When something is off

| What you see | Cause |
|---|---|
| No link after 90 s | Another protocol: step 2 |
| No notification | **Allow the device to perform Home Assistant actions** is off: step 1, then **Send finder link** |
| *Finder link* shows "Too long for this field" | A heat-pump link: copy it from the log, step 2 |
| `Error including file ... No such file or directory` | The folder or file name differs from the `!include` line |
| `Source for extension of ID 'gfa_fehler_01' was not found` | The GFA companion extends a fault the selection does not hold: export both again, step 4 |
| A value reads wrong or not at all | Not every datapoint answers on every firmware: remove it, or [report it](https://github.com/SoulSolistice/esphome_vitohome/issues) |
