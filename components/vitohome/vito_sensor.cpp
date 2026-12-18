#include "vito_sensor.h"
#ifdef USE_SENSOR

#include <cinttypes>
#include <cmath>

#include "decode.h"
#include "esphome/core/log.h"
#include "vitohome.h"

namespace esphome::vitohome {

static const char *const TAG = "vitohome.sensor";

void VitoSensor::dump_config() {
  LOG_SENSOR("  ", "Sensor", this);
  ESP_LOGCONFIG(TAG, "    Address: 0x%04X  Length: %u  scale: %g  signed: %s", this->datapoint_.address(),
                this->datapoint_.length(), this->scale_, this->signed_ ? "yes" : "no");
  if (this->extract_byte_ >= 0) {
    ESP_LOGCONFIG(TAG, "    Extract: %u byte(s) at offset %d of a %u-byte block read", this->extract_len_,
                  this->extract_byte_, this->datapoint_.length());
  }
  if (this->field_mask_ != 0) {
    ESP_LOGCONFIG(TAG, "    Bit mask: 0x%02X", this->field_mask_);
  }
  if (this->status_offset_ >= 0) {
    ESP_LOGCONFIG(TAG, "    Sensor status: byte %d", this->status_offset_);
  }
}

void VitoSensor::handle_response(const ResponseView &response) {
  // vitohome decodes the raw payload itself (decode.h; design_notes.md SS1).
  // A WRITE frame can arrive with data == nullptr and a non-zero length
  // (P300Frame::data()).
  if (response.data == nullptr) {
    ESP_LOGW(TAG, "%s: null response payload", LOG_STR_ARG(this->datapoint_.name()));
    return;
  }
  const uint8_t width = this->field_width_();
  double value = NAN;
  bool ok;
  if (this->field_mask_ != 0) {
    // Unsigned: sensor.py rejects `signed` with bit_mask.
    uint32_t field = 0;
    ok = this->field_value_(response, &field);
    const uint8_t bits = static_cast<uint8_t>(field);
    ok = ok && decode_scaled(&bits, 1, 1, false, this->scale_, &value);
  } else {
    // Big-endian only without extraction: sensor.py rejects it with byte_offset.
    const uint8_t *field = nullptr;
    ok = this->field_bytes_(response, &field) &&
         (this->big_endian_ ? decode_scaled_be(field, width, width, this->signed_, this->scale_, &value)
                            : decode_scaled(field, width, width, this->signed_, this->scale_, &value));
  }
  if (!ok) {
    ESP_LOGW(TAG, "%s: response too short (have %u bytes, need %u)", LOG_STR_ARG(this->datapoint_.name()),
             response.data_length, this->field_end_());
    this->note_read_failure_();
    return;
  }

  if (this->status_offset_ >= 0 && !sensor_status_ok(response.data, response.data_length, this->status_offset_)) {
    // The device answered: not a failed read, so no waiting for repeats.
    ESP_LOGD(TAG, "%s: sensor not fitted or faulty", LOG_STR_ARG(this->datapoint_.name()));
    this->clear_read_failures_();
    this->publish_state(NAN);
    return;
  }

  const float out = static_cast<float>(value);
  if (std::isnan(out) || std::isinf(out)) {
    ESP_LOGW(TAG, "%s: decoded non-finite value, skipping", LOG_STR_ARG(this->datapoint_.name()));
    this->note_read_failure_();
    return;
  }
  ESP_LOGD(TAG, "%s = %.3f", LOG_STR_ARG(this->datapoint_.name()), out);
  this->clear_read_failures_();
  this->publish_state(out);
}

void VitoSensor::note_read_failure_() {
  if (this->count_read_failure_())
    this->publish_state(NAN);
}

void VitoSensor::handle_error(optolink::OptolinkResult /*error*/) { this->note_read_failure_(); }

// --- parts -------------------------------------------------------------------

void VitoSensorPart::handle_response(const ResponseView &response) { this->owner_->on_part_(this->index_, response); }

void VitoSensorPart::handle_error(optolink::OptolinkResult error) { this->owner_->on_part_error_(this->index_, error); }

void VitoPartsSensor::add_part(VitoHomeComponent *hub, const Datapoint &dp, uint32_t factor) {
  const uint8_t index = this->sequence_.count();
  if (!this->sequence_.add_part(factor))
    return;
  if (index == 0) {
    this->datapoint_ = dp;
    return;
  }
  VitoSensorPart &part = this->parts_[index - 1];
  part.owner_ = this;
  part.index_ = index;
  part.datapoint_ = dp;
  part.space_ = this->space_;
  hub->register_entity(&part);
}

void VitoPartsSensor::dump_config() {
  LOG_SENSOR("  ", "Sensor", this);
  for (uint8_t i = 0; i < this->sequence_.count(); ++i) {
    const Datapoint &dp = this->part_(i)->get_datapoint();
    ESP_LOGCONFIG(TAG, "    Part %u: address 0x%04X  length %u  factor %" PRIu32, i + 1, dp.address(), dp.length(),
                  this->sequence_.factor(i));
  }
}

void VitoPartsSensor::on_part_(uint8_t index, const ResponseView &response) {
  const uint8_t length = this->part_(index)->get_datapoint().length();
  if (response.data == nullptr || response.data_length < length || response.unserved_eeprom) {
    ESP_LOGW(TAG, "%s: part %u answered %s", LOG_STR_ARG(this->datapoint_.name()), index + 1,
             response.unserved_eeprom ? "FF FF (cell not in use)" : "too short");
    this->apply_(this->sequence_.on_error(index));
    return;
  }
  uint32_t value = 0;
  for (uint8_t i = length; i-- > 0;)
    value = (value << 8) | response.data[i];
  this->apply_(this->sequence_.on_answer(index, value));
}

void VitoPartsSensor::on_part_error_(uint8_t index, optolink::OptolinkResult /*error*/) {
  this->apply_(this->sequence_.on_error(index));
}

void VitoPartsSensor::apply_(PartsSequence::Step step) {
  switch (step.kind) {
    case PartsSequence::Step::READ:
      if (this->vh_parent_ == nullptr || !this->vh_parent_->request_priority_read(this->part_(step.part))) {
        ESP_LOGW(TAG, "%s: read of part %u not queued", LOG_STR_ARG(this->datapoint_.name()), step.part + 1);
        this->sequence_.abort();
        this->note_read_failure_();
      }
      return;
    case PartsSequence::Step::PUBLISH: {
      const auto out = static_cast<float>(step.value);
      ESP_LOGD(TAG, "%s = %.0f", LOG_STR_ARG(this->datapoint_.name()), out);
      this->clear_read_failures_();
      this->publish_state(out);
      return;
    }
    case PartsSequence::Step::FAIL:
      this->note_read_failure_();
      return;
    case PartsSequence::Step::IGNORE:
    default:
      return;
  }
}

void VitoPartsSensor::note_read_failure_() {
  if (this->count_read_failure_())
    this->publish_state(NAN);
}

}  // namespace esphome::vitohome
#endif  // USE_SENSOR
