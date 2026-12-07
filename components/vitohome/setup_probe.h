#pragma once

// Setup probe: after the identification the hub reads the datapoints that
// Vitosoft's display rules test (coding 00 at 0x7700, solar at 0x7754, ...)
// and logs their raw bytes in the finder link, which the catalog editor
// evaluates (docs/setup_identification.md). Hardware-free, so the native
// suite can run it.

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace esphome::vitohome {

// One read of a probe list: the unit's own address space.
struct SetupProbeRead {
  uint16_t address;
  uint8_t length;
};

// A probe list from the YAML: for one device id, or (device < 0) for any id
// that has no list of its own. `id` names it in example/catalogs/probes.json.
struct SetupProbeList {
  int32_t device;
  const char *id;
  const SetupProbeRead *reads;
  uint16_t count;
};

// How a read ended.
enum class ProbeOutcome : uint8_t {
  ANSWERED = 0,
  // P300 error frame: the unit does not have the address.
  REFUSED = 1,
  // No answer, a short answer, or a link failure.
  SILENT = 2,
};

// The longest read in a list and the most reads it takes: the YAML validator
// enforces both (SETUP_PROBE_MAX_LENGTH / _READS in __init__.py).
constexpr uint8_t SETUP_PROBE_MAX_LENGTH = 8;
constexpr uint16_t SETUP_PROBE_MAX_READS = 200;

// The outcomes and answered bytes of one list, in list order.
class SetupProbeRecord {
 public:
  void begin(const SetupProbeList *list) {
    this->list_ = list;
    this->outcomes_.clear();
    this->bytes_.clear();
    if (list != nullptr) {
      this->outcomes_.reserve(list->count);
      size_t total = 0;
      for (uint16_t i = 0; i < list->count; i++)
        total += list->reads[i].length;
      this->bytes_.reserve(total);
    }
  }

  const SetupProbeList *list() const { return this->list_; }
  bool done() const { return this->list_ == nullptr || this->outcomes_.size() >= this->list_->count; }
  // The read due next; only valid while !done().
  const SetupProbeRead &next() const { return this->list_->reads[this->outcomes_.size()]; }
  size_t answered() const {
    size_t n = 0;
    for (auto outcome : this->outcomes_)
      n += outcome == ProbeOutcome::ANSWERED;
    return n;
  }

  // The answer to next(): fewer bytes than asked count as silence.
  void answer(const uint8_t *data, size_t length) {
    if (this->done())
      return;
    const uint8_t want = this->next().length;
    if (data == nullptr || length < want) {
      this->fail(ProbeOutcome::SILENT);
      return;
    }
    this->bytes_.insert(this->bytes_.end(), data, data + want);
    this->outcomes_.push_back(ProbeOutcome::ANSWERED);
  }

  void fail(ProbeOutcome outcome) {
    if (!this->done())
      this->outcomes_.push_back(outcome);
  }

  // The finder link's pv: base64url without padding over the outcomes, two
  // bits per read, four reads per byte, first read in the top bits, then the
  // answered reads' bytes in list order. The list (probes.json) gives each
  // read's length, so nothing else is needed to split them.
  std::string encode() const {
    std::vector<uint8_t> raw((this->outcomes_.size() + 3) / 4, 0);
    for (size_t i = 0; i < this->outcomes_.size(); i++)
      raw[i / 4] |= static_cast<uint8_t>(static_cast<uint8_t>(this->outcomes_[i]) << (6 - 2 * (i % 4)));
    raw.insert(raw.end(), this->bytes_.begin(), this->bytes_.end());
    return base64url(raw.data(), raw.size());
  }

  static std::string base64url(const uint8_t *data, size_t length) {
    static const char *const ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    std::string out;
    out.reserve((length * 4 + 2) / 3);
    for (size_t i = 0; i < length; i += 3) {
      const uint32_t chunk = (static_cast<uint32_t>(data[i]) << 16) |
                             (i + 1 < length ? static_cast<uint32_t>(data[i + 1]) << 8 : 0u) |
                             (i + 2 < length ? static_cast<uint32_t>(data[i + 2]) : 0u);
      out += ALPHABET[(chunk >> 18) & 0x3F];
      out += ALPHABET[(chunk >> 12) & 0x3F];
      if (i + 1 < length)
        out += ALPHABET[(chunk >> 6) & 0x3F];
      if (i + 2 < length)
        out += ALPHABET[chunk & 0x3F];
    }
    return out;
  }

 private:
  const SetupProbeList *list_{nullptr};
  std::vector<ProbeOutcome> outcomes_;
  std::vector<uint8_t> bytes_;
};

// The list for a device id: its own, else the one without a device, else none.
inline const SetupProbeList *pick_setup_probe_list(const std::vector<SetupProbeList> &lists, int32_t device) {
  const SetupProbeList *fallback = nullptr;
  for (const auto &list : lists) {
    if (list.device == device)
      return &list;
    if (list.device < 0 && fallback == nullptr)
      fallback = &list;
  }
  return fallback;
}

// GWG 0x2053: the operating unit. The VR20 reports hardware index 0x01 (VBEM)
// with a BES as well (#35), so the identification reads XRAM 0x10/0x11 and
// 0x67. 0x67 reads 03 with a BES and 0F with a BEM or none. 0x10/0x11 read
// 0F 0F with a BEM and count down without a panel; with a BES they read 0E 0E,
// or 01 E6 after it was plugged back in. Vitosoft reads none of these addresses.
static constexpr uint16_t GWG_PANEL_DEVICE = 0x2053;
static constexpr uint16_t GWG_PANEL_ADDRESS = 0x0010;
static constexpr uint16_t GWG_PANEL_TYPE_ADDRESS = 0x0067;

// `panel` is (0x10 << 16) | (0x11 << 8) | 0x67, negative when unread.
inline bool gwg_panel_is_bes(int32_t panel) { return panel >= 0 && (panel & 0xFF) == 0x03; }

inline const char *gwg_panel_name(int32_t panel) {
  if (gwg_panel_is_bes(panel))
    return "BES";
  if (panel == 0x0F0F0F)
    return "BEM";
  return nullptr;
}

// The hardware index Vitosoft's tables give the panel's family (0x01 VBEM,
// 0x02 VBES), where the read one is unread or one of those two; else `hw`.
inline int gwg_panel_hw(int32_t panel, int hw) {
  if (gwg_panel_name(panel) == nullptr || (hw >= 0 && hw != 0x01 && hw != 0x02))
    return hw;
  return gwg_panel_is_bes(panel) ? 0x02 : 0x01;
}

}  // namespace esphome::vitohome
