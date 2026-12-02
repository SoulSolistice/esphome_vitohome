#pragma once
#include <cstdint>

namespace esphome::vitohome {

// A value the device keeps in several cells, most significant first, such as
// the GWG burner hours: hundreds at EEPROM 0x18, units at 0x17. The cells are
// separate telegrams, so a carry between two reads mixes old and new digits
// (94|99 -> 95|00 reads as 9400 or 9599). The sequence reads every part, then
// the parts but the last once more, and takes the value only when the second
// reads match the first. Pure, for the host proofs (tests/native).
class PartsSequence {
 public:
  static constexpr uint8_t MAX_PARTS = 4;
  // Rounds before a sequence gives up: a mismatch starts another.
  static constexpr uint8_t MAX_ROUNDS = 3;

  struct Step {
    enum Kind : uint8_t {
      IGNORE,   // an answer the sequence did not ask for
      READ,     // read `part` next
      PUBLISH,  // `value` is the total
      FAIL,     // count a failed read
    };
    Kind kind;
    uint8_t part;
    uint64_t value;
  };

  // Each part's factor, most significant first; codegen checks that they
  // descend.
  bool add_part(uint32_t factor) {
    if (this->count_ >= MAX_PARTS || factor == 0)
      return false;
    this->factors_[this->count_++] = factor;
    return true;
  }
  uint8_t count() const { return this->count_; }
  uint32_t factor(uint8_t part) const { return this->factors_[part]; }

  // An answer for `part`. The first part's answer starts a sequence; so does
  // one that arrives out of turn, as a poll of the first part may.
  Step on_answer(uint8_t part, uint32_t value) {
    if (part >= this->count_)
      return {Step::IGNORE, 0, 0};
    if (this->step_ < 0 || part != this->expected_()) {
      if (part != 0)
        return {Step::IGNORE, 0, 0};
      if (this->step_ < 0)
        this->round_ = 0;
      this->step_ = 0;
    }
    // A digit at or above the next higher part's factor is no digit: a cell
    // that answered garbage.
    if (part > 0 && static_cast<uint64_t>(value) * this->factors_[part] >= this->factors_[part - 1])
      return this->fail_();
    if (this->step_ < this->count_) {
      this->values_[part] = value;
    } else if (this->values_[part] != value) {
      if (++this->round_ >= MAX_ROUNDS)
        return this->fail_();
      // The fresh first part starts the next round.
      if (part == 0) {
        this->values_[0] = value;
        this->step_ = 1;
        return {Step::READ, 1, 0};
      }
      this->step_ = 0;
      return {Step::READ, 0, 0};
    }
    ++this->step_;
    if (this->step_ < 2 * this->count_ - 1)
      return {Step::READ, this->expected_(), 0};
    this->step_ = -1;
    uint64_t total = 0;
    for (uint8_t i = 0; i < this->count_; ++i)
      total += static_cast<uint64_t>(this->values_[i]) * this->factors_[i];
    return {Step::PUBLISH, 0, total};
  }

  // A failed read of `part`: ends the sequence when it was the one asked for,
  // or a poll of the first part.
  Step on_error(uint8_t part) {
    if (part == 0 || (this->step_ >= 0 && part == this->expected_()))
      return this->fail_();
    return {Step::IGNORE, 0, 0};
  }

  // A read could not be queued.
  void abort() { this->step_ = -1; }
  bool running() const { return this->step_ >= 0; }

 protected:
  uint8_t expected_() const {
    const int8_t n = static_cast<int8_t>(this->count_);
    return static_cast<uint8_t>(this->step_ < n ? this->step_ : this->step_ - n);
  }
  Step fail_() {
    this->step_ = -1;
    return {Step::FAIL, 0, 0};
  }

  uint32_t factors_[MAX_PARTS]{};
  uint32_t values_[MAX_PARTS]{};
  uint8_t count_{0};
  uint8_t round_{0};
  // -1: idle. 0..count-1: the first reads, count..2*count-2: the second reads
  // of the parts but the last.
  int8_t step_{-1};
};

}  // namespace esphome::vitohome
