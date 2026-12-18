#pragma once

#include <cstdint>

namespace esphome {
struct LogString;  // esphome/core/log.h
}  // namespace esphome

namespace esphome::vitohome {

// An address and a length on the device, and a name for the log. The entity
// decodes and encodes the bytes itself (decode.h).
class Datapoint {
 public:
  constexpr Datapoint(const LogString *name, uint16_t address, uint8_t length)
      : name_(name), address_(address), length_(length) {}
  // Until the entity's own one is set.
  Datapoint() : name_(reinterpret_cast<const LogString *>("uninitialized")) {}

  // In flash on ESP8266 (LOG_STR()): only a log call's %s reads it, through
  // LOG_STR_ARG().
  const LogString *name() const { return this->name_; }
  uint16_t address() const { return this->address_; }
  uint8_t length() const { return this->length_; }

 private:
  const LogString *name_;
  uint16_t address_{0};
  uint8_t length_{1};
};

}  // namespace esphome::vitohome
