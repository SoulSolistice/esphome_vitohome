#include "vitohome.h"

#include <string>

#include "esphome/core/log.h"

namespace esphome::vitohome {

static const char *const TAG = "vitohome";

// ---------------------------------------------------------------------------
// Identification (identify.h), then the setup probe (setup_probe.h)
// ---------------------------------------------------------------------------

void VitoHomeComponent::ident_start_() {
  this->probing_ = false;
  this->ident_.start();
  // dispatch_next_() sends each read when the bus is free.
}

IdentSequence::Read VitoHomeComponent::ident_read_() const {
  if (!this->probing_)
    return this->ident_.read();
  const SetupProbeRead &read = this->setup_probe_.next();
  return {read.address, read.length};
}

void VitoHomeComponent::ident_handle_response_(const ResponseView &response) {
  // A live check on P300 only; KW and GWG echo the request address.
  const uint16_t address = this->ident_read_().address;
  if (response.address != address) {
    ESP_LOGW(TAG, "Identification response address 0x%04X does not match in-flight 0x%04X", response.address, address);
    this->ident_handle_error_();
    return;
  }
  if (response.data_length != 0 && response.data == nullptr) {
    ESP_LOGW(TAG, "Identification response has length %u but no payload", response.data_length);
    this->ident_handle_error_();
    return;
  }

  if (this->probing_) {
    this->setup_probe_.answer(response.data, response.data_length);
    this->ident_probe_next_();
    return;
  }
  const IdentSequence::Step step = this->ident_.step();
  this->ident_.answer(response.data, response.data_length);
  if (step == IdentSequence::Step::READ_GFA && this->ident_.ident().gfa < 0) {
    ESP_LOGD(TAG, "No burner-control chip at 0x7650");
  }
  if (step == IdentSequence::Step::READ_F0 && this->ident_.ident().f0 < 0) {
    ESP_LOGD(TAG, "No extended identification (F0) at 0x00F0");
  }
  if (this->ident_.done())
    this->ident_finish_();
}

void VitoHomeComponent::ident_handle_error_() {
  // For this failure only: one without an engine result (the watchdog, an
  // answer for another address) is silence, whatever the read before it got.
  const optolink::OptolinkResult error = this->ident_error_;
  this->ident_error_ = optolink::OptolinkResult::TIMEOUT;
  if (this->probing_) {
    this->setup_probe_.fail(error == optolink::OptolinkResult::DEVICE_ERROR ? ProbeOutcome::REFUSED
                                                                            : ProbeOutcome::SILENT);
    this->ident_probe_next_();
    return;
  }
  this->ident_.fail();
  if (this->ident_.done())
    this->ident_finish_();
}

void VitoHomeComponent::ident_finish_() {
  const DeviceIdent &id = this->ident_.ident();
  const std::string identification = ident_text(id);
  ESP_LOGI(TAG, "Device identification: %s", identification.c_str());

  // The setup probe runs after the identification and before regular polling;
  // the link waits for its bytes.
  const SetupProbeList *list = id.known() ? pick_setup_probe_list(this->setup_probe_lists_, id.device()) : nullptr;
  this->setup_probe_.begin(list);
  if (list != nullptr && list->count > 0) {
    ESP_LOGI(TAG, "Setup probe: list %s, %u reads", list->id, list->count);
    this->probing_ = true;
  } else {
    this->ident_link_ready_();
  }

  if (id.sw < 0 && id.group >= 0) {
    ESP_LOGI(TAG, "Software index (0xFB) unavailable - when picking datapoints from the "
                  "Vitosoft data, match on the family only and verify on the wire.");
  }

#ifdef USE_TEXT_SENSOR
  for (uint16_t i = 0; i < this->device_id_sensor_count_; i++) {
    if (this->device_id_sensors_[i] != nullptr)
      this->device_id_sensors_[i]->publish_state(identification);
  }
#endif
}

void VitoHomeComponent::ident_probe_next_() {
  if (!this->setup_probe_.done())
    return;
  this->probing_ = false;
  ESP_LOGI(TAG, "Setup probe: %u of %u reads answered", static_cast<unsigned>(this->setup_probe_.answered()),
           this->setup_probe_.list()->count);
  this->ident_link_ready_();
}

void VitoHomeComponent::ident_link_ready_() {
  this->ident_log_link_();
  const std::string link = this->ident_full_link_();
  if (!link.empty())
    this->finder_link_callback_.call(link);
}

std::string VitoHomeComponent::ident_full_link_() const {
  if (!this->ident_done_())
    return {};
  return ident_finder_link(this->ident_.ident(), this->setup_probe_);
}

bool VitoHomeComponent::send_finder_link() {
  const std::string link = this->ident_full_link_();
  if (link.empty()) {
    ESP_LOGW(TAG, "No finder link yet: the identification or the setup probe is not done");
    return false;
  }
  this->finder_link_callback_.call(link);
  return true;
}

// The catalog finder link; after a setup probe with &pl= (the list) and &pv=
// (its bytes, setup_probe.h). A link longer than the logger takes on one line
// is logged without pv, which follows on numbered "Setup values n/m:" lines;
// the finder's paste field joins them.
void VitoHomeComponent::ident_log_link_() {
  char url[CATALOG_FINDER_URL_SIZE];
  if (!ident_finder_url(this->ident_.ident(), url, sizeof(url)))
    return;
  const SetupProbeList *list = this->setup_probe_.list();
  if (list == nullptr) {
    ESP_LOGI(TAG, "Find the matching datapoint catalog: %s", url);
    return;
  }
  const std::string values = this->setup_probe_.encode();
  // The logger's default line buffer is 512 bytes, with the line's prefix.
  constexpr size_t LINE = 300;
  if (values.size() <= LINE) {
    ESP_LOGI(TAG, "Find the matching datapoint catalog: %s&pl=%s&pv=%s", url, list->id, values.c_str());
    return;
  }
  const size_t parts = (values.size() + LINE - 1) / LINE;
  ESP_LOGI(TAG, "Find the matching datapoint catalog: %s&pl=%s (paste this line and the %u below into the finder)", url,
           list->id, static_cast<unsigned>(parts));
  for (size_t i = 0; i < parts; i++) {
    ESP_LOGI(TAG, "Setup values %u/%u: %s", static_cast<unsigned>(i + 1), static_cast<unsigned>(parts),
             values.substr(i * LINE, LINE).c_str());
  }
}

}  // namespace esphome::vitohome
