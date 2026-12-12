#pragma once
#include "esphome/core/defines.h"

#ifdef USE_SENSOR
#include "esphome/components/sensor/sensor.h"
#include "esphome/core/component.h"
#include "parts_read.h"
#include "vito_entity.h"

namespace esphome::vitohome {

class VitoSensor final : public sensor::Sensor, public Component, public VitoEntityBase {
 public:
  // Component-side conversion: the raw little-endian payload is
  // extracted as int64/uint64, scaled in double, and only the final value is
  // narrowed to ESPHome's float32 state. This is what fixes the precision
  // loss of float32-pipeline decodes for 4-byte counters (see decode.h).
  void set_scale(double scale) { this->scale_ = scale; }
  void set_signed(bool s) { this->signed_ = s; }
  // RotateBytes: assemble the raw integer big-endian (read_be) before scaling.
  void set_big_endian(bool b) { this->big_endian_ = b; }
  // `status_offset`: the block's status byte (sensor_status_ok(), decode.h).
  void set_status_offset(int8_t offset) { this->status_offset_ = offset; }

  void dump_config() override;
  void handle_response(const ResponseView &response) override;
  void handle_error(optolink::OptolinkResult error) override;
  const char *entity_kind() const override { return "sensor"; }

 protected:
  // A failed read (protocol error, short or non-finite answer): publishes NAN
  // once UNKNOWN_AFTER_READ_FAILURES are reached (VitoEntityBase).
  void note_read_failure_();

  double scale_{1.0};
  bool signed_{false};
  bool big_endian_{false};
  int8_t status_offset_{-1};
};

class VitoPartsSensor;

// A part after the first of a VitoPartsSensor: read only when the sensor asks
// for it, its answers go to the sensor.
class VitoSensorPart final : public VitoEntityBase {
  friend class VitoPartsSensor;

 public:
  bool wants_polling() const override { return false; }
  void handle_response(const ResponseView &response) override;
  void handle_error(optolink::OptolinkResult error) override;
  const char *entity_kind() const override { return "sensor"; }
  void dump_config() override {}

 protected:
  VitoPartsSensor *owner_{nullptr};
  uint8_t index_{0};
};

// `parts:`: a value the device keeps in several cells, most significant first
// (parts_read.h). The sensor polls the first part and reads the others right
// after it, at the head of the read lane.
class VitoPartsSensor final : public sensor::Sensor, public Component, public VitoEntityBase {
 public:
  // In order, after set_access(): every part reads in the sensor's space.
  void add_part(VitoHomeComponent *hub, const Datapoint &dp, uint32_t factor);

  void dump_config() override;
  void handle_response(const ResponseView &response) override { this->on_part_(0, response); }
  void handle_error(optolink::OptolinkResult error) override { this->on_part_error_(0, error); }
  const char *entity_kind() const override { return "sensor"; }

 protected:
  friend class VitoSensorPart;
  void on_part_(uint8_t index, const ResponseView &response);
  void on_part_error_(uint8_t index, optolink::OptolinkResult error);
  void apply_(PartsSequence::Step step);
  // Publishes NAN once UNKNOWN_AFTER_READ_FAILURES are reached.
  void note_read_failure_();
  VitoEntityBase *part_(uint8_t index) {
    return index == 0 ? static_cast<VitoEntityBase *>(this) : &this->parts_[index - 1];
  }

  PartsSequence sequence_;
  VitoSensorPart parts_[PartsSequence::MAX_PARTS - 1];
};

}  // namespace esphome::vitohome
#endif  // USE_SENSOR
