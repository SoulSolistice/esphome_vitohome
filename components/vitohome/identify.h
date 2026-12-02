#pragma once

// The device identification: the reads after the link comes up, what they
// fill in, and how the log and the catalog finder show it. Hardware-free, so
// the native suite can run it (tests/native/proof_identify.cpp).

#include <cinttypes>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <string>

#include "setup_probe.h"

namespace esphome::vitohome {

// What the identification read; -1 where a field is unread or absent.
struct DeviceIdent {
  // 0xF8 group, 0xF9 controller: the device id.
  int group{-1};
  int controller{-1};
  // 0xFA hardware index, 0xFB software index.
  int hw{-1};
  int sw{-1};
  // Burner-control chip at 0x7650; also -1 for a unit without one (error
  // frame on P300, 0x00 or 0xFF on KW).
  int gfa{-1};
  // The two bytes at 0x00F0/0x00F1, 0xF0 high; also -1 for FF FF, KW's
  // answer for an address the unit lacks. Uninterpreted on the device.
  int f0{-1};
  // GWG 0x2053: XRAM 0x10, 0x11 and 0x67 as (0x10 << 16) | (0x11 << 8) | 0x67.
  int32_t panel{-1};

  bool known() const { return this->group >= 0 && this->controller >= 0; }
  int32_t device() const { return this->known() ? (this->group << 8) | this->controller : -1; }
};

// The reads, one at a time. READ4 reads F8..FB at once; a short answer or a
// failure falls back to one byte each. Every step fails soft: its field stays
// unknown and the next step follows. After the software index, GWG reads the
// operating unit's bytes for 0x2053 and stops; the others read the burner
// control and F0.
class IdentSequence {
 public:
  enum class Step : uint8_t {
    IDLE,
    READ4,
    READ_F8,
    READ_F9,
    READ_FA,
    READ_FB,
    READ_GFA,
    READ_F0,
    READ_PANEL,
    READ_PANEL_TYPE,
    DONE,
  };
  struct Read {
    uint16_t address;
    uint8_t length;
  };

  explicit IdentSequence(bool gwg) : gwg_(gwg) {}

  // Again after a failed identification: the fields read before stay until
  // read anew; the panel is read anew or not at all.
  void start() {
    this->ident_.panel = -1;
    this->step_ = Step::READ4;
  }

  Step step() const { return this->step_; }
  bool running() const { return this->step_ != Step::IDLE && this->step_ != Step::DONE; }
  bool done() const { return this->step_ == Step::DONE; }
  // The panel's bytes are in XRAM.
  bool xram() const { return this->step_ == Step::READ_PANEL || this->step_ == Step::READ_PANEL_TYPE; }
  const DeviceIdent &ident() const { return this->ident_; }

  // The read due; {0, 0} when none is.
  Read read() const {
    switch (this->step_) {
      case Step::READ4:
        return {0x00F8, 4};
      case Step::READ_F8:
        return {0x00F8, 1};
      case Step::READ_F9:
        return {0x00F9, 1};
      case Step::READ_FA:
        return {0x00FA, 1};
      case Step::READ_FB:
        return {0x00FB, 1};
      case Step::READ_GFA:
        return {0x7650, 1};
      case Step::READ_F0:
        return {0x00F0, 2};
      case Step::READ_PANEL:
        return {GWG_PANEL_ADDRESS, 2};
      case Step::READ_PANEL_TYPE:
        return {GWG_PANEL_TYPE_ADDRESS, 1};
      default:
        return {0, 0};
    }
  }

  // The answer to read(): `length` bytes, fewer than asked for leave the
  // field unknown.
  void answer(const uint8_t *data, uint8_t length) {
    if (data == nullptr)
      length = 0;
    DeviceIdent &id = this->ident_;
    switch (this->step_) {
      case Step::READ4:
        if (length < 4) {
          this->step_ = Step::READ_F8;
          return;
        }
        id.group = data[0];
        id.controller = data[1];
        id.hw = data[2];
        id.sw = data[3];
        this->after_sw_();
        return;
      case Step::READ_F8:
        if (length >= 1)
          id.group = data[0];
        this->step_ = Step::READ_F9;
        return;
      case Step::READ_F9:
        if (length >= 1)
          id.controller = data[0];
        this->step_ = Step::READ_FA;
        return;
      case Step::READ_FA:
        if (length >= 1)
          id.hw = data[0];
        this->step_ = Step::READ_FB;
        return;
      case Step::READ_FB:
        if (length >= 1)
          id.sw = data[0];
        this->after_sw_();
        return;
      case Step::READ_GFA:
        // 0x00 is an unprogrammed cell, 0xFF KW's fill: no chip.
        if (length >= 1 && data[0] != 0x00 && data[0] != 0xFF)
          id.gfa = data[0];
        this->step_ = Step::READ_F0;
        return;
      case Step::READ_F0:
        // 00 00 is a value: the generic variant of a family F0 subdivides.
        if (length >= 2 && !(data[0] == 0xFF && data[1] == 0xFF))
          id.f0 = (data[0] << 8) | data[1];
        this->step_ = Step::DONE;
        return;
      case Step::READ_PANEL:
        if (length < 2) {
          this->step_ = Step::DONE;
          return;
        }
        id.panel = (data[0] << 16) | (data[1] << 8);
        this->step_ = Step::READ_PANEL_TYPE;
        return;
      case Step::READ_PANEL_TYPE:
        id.panel = length >= 1 ? id.panel | data[0] : -1;
        this->step_ = Step::DONE;
        return;
      default:
        return;
    }
  }

  // The read failed: the step's field stays unknown.
  void fail() {
    switch (this->step_) {
      case Step::READ4:
        this->step_ = Step::READ_F8;
        return;
      case Step::READ_F8:
        this->step_ = Step::READ_F9;
        return;
      case Step::READ_F9:
        this->step_ = Step::READ_FA;
        return;
      case Step::READ_FA:
        this->step_ = Step::READ_FB;
        return;
      case Step::READ_FB:
        this->after_sw_();
        return;
      case Step::READ_GFA:
        this->step_ = Step::READ_F0;
        return;
      case Step::READ_F0:
        this->step_ = Step::DONE;
        return;
      case Step::READ_PANEL:
      case Step::READ_PANEL_TYPE:
        this->ident_.panel = -1;
        this->step_ = Step::DONE;
        return;
      default:
        return;
    }
  }

 protected:
  void after_sw_() {
    if (!this->gwg_) {
      this->step_ = Step::READ_GFA;
      return;
    }
    // GWG addresses one byte: no 0x7650, no F0.
    this->step_ = this->ident_.device() == GWG_PANEL_DEVICE ? Step::READ_PANEL : Step::DONE;
  }

  bool gwg_;
  Step step_{Step::IDLE};
  DeviceIdent ident_;
};

// Names for the identification at 0xF8/0xF9, for the log: only units seen on
// the wire; the catalog finder does the matching. `hw` is the hardware index
// (0xFA), or the operating unit's (gwg_panel_hw), negative when unread; only
// GWG needs it.
inline const char *ident_family_name(uint16_t ident, int hw = -1) {
  switch (ident) {
    case 0x20CB:
      return "VScotHO1";
    case 0x2098:
      return "V200KW2";
    case 0x2094:
      return "V200KW1";
    case 0x2053:
      // Four GWG families share 0x2053. Vitosoft's ecnDataPointType rows tell
      // them apart by IdentificationExtension's high byte, the hardware index:
      // 0x01 VBEM, 0x02 VBES, 0x08 VWMS, 0x10 VBT2 (the low byte is the
      // software index).
      switch (hw) {
        case 0x01:
          return "GWG_VBEM";
        case 0x02:
          return "GWG_VBES";
        case 0x08:
          return "GWG_VWMS";
        case 0x10:
          return "GWG_VBT2";
        default:
          return "GWG";
      }
    case 0x2054:
      return "GWG_BT2";
    default:
      return nullptr;
  }
}

// Burner-control chip names from Vitosoft's table (eventvaluetype
// Kennung_FA_Chip~<n>: "24h - NEC"), for the log. The byte at 0x7650
// (GFA_Kennung) selects the GFA fault texts
// (example/catalogs/<lang>/gfa/chip_<XX>.yaml). VScotHO1_72 reads 0x24.
inline const char *gfa_chip_name(int chip) {
  switch (chip) {
    case 0x20:
      return "GFA";
    case 0x21:
      return "SCOT";
    case 0x22:
      return "Dover";
    case 0x23:
      return "CES";
    case 0x24:
      return "NEC";
    case 0x25:
      return "ET";
    case 0x26:
      return "Scot eSTB";
    case 0x27:
      return "Vi";
    case 0x41:
      return "ÖFA";  // oil burner control
    case 0x42:
      return "ÖFA (Vi)";
    default:
      return nullptr;
  }
}

// Catalog finder (web/, on GitHub Pages). The identification bytes go in the
// query string; the page matches them against example/catalogs/resolve.json.
// The device never fetches it.
inline constexpr const char *CATALOG_FINDER_URL = "https://soulsolistice.github.io/esphome_vitohome/";
inline constexpr size_t CATALOG_FINDER_URL_SIZE = 100;

// For the log and the device_id text sensors.
inline std::string ident_text(const DeviceIdent &id) {
  if (!id.known())
    return "unknown (identification reads failed)";
  char buffer[96];
  const auto device = static_cast<uint16_t>(id.device());
  const char *family = ident_family_name(device, gwg_panel_hw(id.panel, id.hw));
  int offset = snprintf(buffer, sizeof(buffer), "0x%04X%s%s%s", device, family != nullptr ? " (" : "",
                        family != nullptr ? family : "", family != nullptr ? ")" : "");
  const auto room = [&offset, &buffer]() { return offset > 0 && offset < static_cast<int>(sizeof(buffer)); };
  if (id.hw >= 0 && room())
    offset += snprintf(buffer + offset, sizeof(buffer) - offset, " HW=0x%02X", id.hw);
  if (id.sw >= 0 && room())
    offset += snprintf(buffer + offset, sizeof(buffer) - offset, " SW=0x%02X", id.sw);
  if (id.gfa >= 0 && room()) {
    const char *chip = gfa_chip_name(id.gfa);
    offset += snprintf(buffer + offset, sizeof(buffer) - offset, " GFA=0x%02X%s%s%s", id.gfa,
                       chip != nullptr ? " (" : "", chip != nullptr ? chip : "", chip != nullptr ? ")" : "");
  }
  if (id.f0 >= 0 && room())
    offset += snprintf(buffer + offset, sizeof(buffer) - offset, " F0=0x%04X", id.f0);
  if (id.panel >= 0 && room()) {
    const char *panel = gwg_panel_name(id.panel);
    snprintf(buffer + offset, sizeof(buffer) - offset, " PANEL=0x%06" PRIX32 "%s%s%s", static_cast<uint32_t>(id.panel),
             panel != nullptr ? " (" : "", panel != nullptr ? panel : "", panel != nullptr ? ")" : "");
  }
  return std::string(buffer);
}

// The finder link without the setup probe's bytes; false without a device id.
inline bool ident_finder_url(const DeviceIdent &id, char *buffer, size_t size) {
  if (!id.known())
    return false;
  int offset = snprintf(buffer, size, "%s?id=%02X%02X", CATALOG_FINDER_URL, id.group, id.controller);
  const auto room = [&offset, size]() { return offset > 0 && offset < static_cast<int>(size); };
  if (id.hw >= 0 && room())
    offset += snprintf(buffer + offset, size - offset, "&hw=%02X", id.hw);
  if (id.sw >= 0 && room())
    offset += snprintf(buffer + offset, size - offset, "&sw=%02X", id.sw);
  if (id.gfa >= 0 && room())
    offset += snprintf(buffer + offset, size - offset, "&gfa=%02X", id.gfa);
  if (id.f0 >= 0 && room())
    offset += snprintf(buffer + offset, size - offset, "&f0=%04X", id.f0);
  if (id.panel >= 0 && room())
    snprintf(buffer + offset, size - offset, "&panel=%06" PRIX32, static_cast<uint32_t>(id.panel));
  return true;
}

// The whole finder link: with a setup probe, &pl= (the list) and &pv= (its
// bytes); empty without a device id or while the probe runs.
inline std::string ident_finder_link(const DeviceIdent &id, const SetupProbeRecord &probe) {
  char url[CATALOG_FINDER_URL_SIZE];
  if (!ident_finder_url(id, url, sizeof(url)))
    return {};
  std::string link = url;
  const SetupProbeList *list = probe.list();
  if (list == nullptr)
    return link;
  if (!probe.done())
    return {};
  link += "&pl=";
  link += list->id;
  link += "&pv=";
  link += probe.encode();
  return link;
}

}  // namespace esphome::vitohome
