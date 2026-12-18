#include "vito_select.h"
#ifdef USE_SELECT

#include <algorithm>
#include <cinttypes>

#include "decode.h"
#include "esphome/core/hal.h"
#include "esphome/core/log.h"
#include "vitohome.h"

namespace esphome::vitohome {

static const char *const TAG = "vitohome.select";

void VitoSelect::dump_config() {
  LOG_SELECT("  ", "Select", this);
  ESP_LOGCONFIG(TAG, "    Address: 0x%04X  Length: %u  Options: %u", this->datapoint_.address(),
                this->datapoint_.length(), this->raw_value_count_);
  if (this->extract_byte_ >= 0) {
    ESP_LOGCONFIG(TAG, "    Extract: %u byte(s) at offset %d of a %u-byte block read", this->extract_len_,
                  this->extract_byte_, this->datapoint_.length());
  }
  if (this->field_mask_ != 0) {
    ESP_LOGCONFIG(TAG, "    Bit mask: 0x%02X (writes are read-modify-write)", this->field_mask_);
  }
  if (this->write_path_.block_width != 0) {
    ESP_LOGCONFIG(TAG, "    Write: whole %u-byte block, read-modify-write of %u byte(s) at offset %u",
                  this->get_write_datapoint().length(), this->write_path_.block_width, this->write_path_.block_offset);
  }
}

void VitoSelect::control(size_t index) {
  if (index >= this->raw_value_count_) {
    ESP_LOGE(TAG, "%s: index %zu out of range", LOG_STR_ARG(this->datapoint_.name()), index);
    return;
  }
  uint32_t raw;
  progmem_memcpy(&raw, &this->raw_values_[index], sizeof(raw));
  // Bit field: the option value is the FIELD value, staged as one byte; the hub
  // merges it into the byte it reads first (read-modify-write). select.py
  // checks every option against the mask width; this is the runtime twin.
  if (this->field_mask_ != 0 && raw > bit_field_max(this->field_mask_)) {
    ESP_LOGE(TAG, "%s: option value 0x%02" PRIX32 " does not fit bit_mask 0x%02X - not written",
             LOG_STR_ARG(this->datapoint_.name()), raw, this->field_mask_);
    return;
  }
  // encode_raw_le() clamps the write length to the staging buffer and returns
  // the effective width, so an over-long write-datapoint length can't make
  // set_write_payload_() copy past buf. Shared with VitoSwitch::write_state().
  uint8_t buf[4];
  const uint8_t len = encode_raw_le(raw, this->staged_width(), buf, sizeof(buf));
  if (len == 0) {
    ESP_LOGE(TAG, "%s: zero-length write datapoint", LOG_STR_ARG(this->datapoint_.name()));
    return;
  }
  if (!this->set_write_payload_(buf, len)) {
    ESP_LOGE(TAG, "%s: failed to stage write payload", LOG_STR_ARG(this->datapoint_.name()));
    return;
  }
  this->pending_index_ = index;
  if (this->vh_parent_ == nullptr || !this->vh_parent_->request_write(this)) {
    ESP_LOGE(TAG, "%s: write could not be queued", LOG_STR_ARG(this->datapoint_.name()));
    return;
  }
  ESP_LOGD(TAG, "%s: queued write option %zu (raw 0x%02" PRIX32 ")", LOG_STR_ARG(this->datapoint_.name()), index, raw);
}

void VitoSelect::handle_response(const ResponseView &response) {
  uint32_t raw = 0;
  if (!this->field_value_(response, &raw)) {
    ESP_LOGW(TAG, "%s: response too short (have %u bytes, need %u)", LOG_STR_ARG(this->datapoint_.name()),
             response.data_length, this->field_end_());
    return;
  }
  for (uint16_t i = 0; i < this->raw_value_count_; i++) {
    uint32_t option;
    progmem_memcpy(&option, &this->raw_values_[i], sizeof(option));
    if (option == raw) {
      ESP_LOGD(TAG, "%s = option %u (raw 0x%02" PRIX32 ")", LOG_STR_ARG(this->datapoint_.name()), i, raw);
      this->publish_state(i);
      return;
    }
  }
  // ESPHome selects can only publish mapped options; an unmapped wire value
  // stays unpublished and is surfaced in the log instead. 0xFF in every byte
  // is an address the unit does not serve (GWG `be` on a BES), not news each
  // poll.
  const uint8_t *bytes = nullptr;
  if (this->field_bytes_(response, &bytes) &&
      std::all_of(bytes, bytes + this->field_width_(), [](uint8_t b) { return b == 0xFF; })) {
    ESP_LOGD(TAG, "%s: 0xFF, not an option: unknown", LOG_STR_ARG(this->datapoint_.name()));
    return;
  }
  ESP_LOGW(TAG, "%s: device value 0x%02" PRIX32 " is not in the configured options",
           LOG_STR_ARG(this->datapoint_.name()), raw);
}

void VitoSelect::handle_write_response(const ResponseView & /*response*/) {
  if (!this->write_path_.read_back) {
    this->publish_state(this->pending_index_);
  }
}

void VitoSelect::handle_error(optolink::OptolinkResult /*error*/) {
  // Keeps the last value: ESPHome has no public way to report this entity type
  // as unknown. The hub's connectivity sensor shows a lost link.
}

}  // namespace esphome::vitohome
#endif  // USE_SELECT
