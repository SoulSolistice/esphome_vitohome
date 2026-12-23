// Every value every catalog lets a user write, through the component's own
// codec (decode.h): encode, merge into the block, read back, decode. Reads the
// shapes of shapes.py on stdin.
#include <cinttypes>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <limits>
#include <sstream>
#include <string>
#include <vector>

#include "decode.h"

using namespace esphome::vitohome;

namespace {
constexpr uint8_t OLD[] = {0x00, 0xFF, 0xA5};
// A float holds every whole number up to here; two counters allow more.
constexpr uint64_t FLOAT_STEPS = 1ULL << 24;
uint64_t values = 0, refusals = 0;
int failures = 0, cut = 0;

void fail(const std::string &shape, const char *what, double value) {
  if (failures++ < 20)
    std::printf("FAIL  %s: %s at %.10g\n", shape.c_str(), what, value);
}

struct Field {
  int block, offset, width, mask;
};

// Merges the staged field into each old block; only the field's own bits may
// change, and the read-back check must take the block for confirmed.
bool merge_ok(const Field &f, const uint8_t *staged, std::vector<uint8_t> *merged) {
  for (const uint8_t fill : OLD) {
    std::vector<uint8_t> old(f.block, fill), out(f.block, 0x5A);
    if (!merge_block_field(old.data(), f.block, f.offset, f.width, f.mask, staged, out.data()))
      return false;
    for (int i = 0; i < f.block; i++) {
      const bool in_field = i >= f.offset && i < f.offset + f.width;
      const int own = !in_field ? 0 : f.mask != 0 ? f.mask : 0xFF;
      if (((old[i] ^ out[i]) & ~own & 0xFF) != 0)
        return false;
    }
    if (check_read_back(out.data(), out.data(), f.block, f.offset, f.width, f.mask) != ReadBack::CONFIRMED)
      return false;
    *merged = out;
  }
  return true;
}

void number(const std::string &shape, std::istringstream &in) {
  Field f{};
  int is_signed = 0;
  double scale = 0, offset = 0, lo = 0, hi = 0, step = 0;
  in >> f.block >> f.offset >> f.width >> f.mask >> is_signed >> scale >> offset >> lo >> hi >> step;
  const bool sign = is_signed != 0 && f.mask == 0;
  auto steps = static_cast<uint64_t>(std::floor((hi - lo) / step + 1e-6));
  if (steps > FLOAT_STEPS) {
    steps = FLOAT_STEPS;
    cut++;
  }
  const uint64_t top = f.mask != 0 ? bit_field_max(f.mask) : 0;
  int64_t last = std::numeric_limits<int64_t>::min();
  for (uint64_t k = 0; k <= steps; k++) {
    // Home Assistant sends the value as a float.
    const auto value = static_cast<float>(lo + static_cast<double>(k) * step);
    const double raw_value = static_cast<double>(value) - offset;
    uint8_t staged[4] = {};
    std::vector<uint8_t> block;
    values++;
    if (!encode_scaled(raw_value, scale, sign, f.width, staged) || (f.mask != 0 && staged[0] > top))
      return fail(shape, "a value inside the limits is refused", value);
    if (!merge_ok(f, staged, &block))
      return fail(shape, "the write changes bits outside the field", value);
    double got = 0;
    int64_t raw = 0;
    if (f.mask != 0) {
      uint32_t bits = 0;
      if (!extract_field(block.data(), block.size(), f.offset, f.width, f.mask, &bits))
        return fail(shape, "the written field does not read back", value);
      raw = bits;
      got = bits * scale;
    } else {
      const uint8_t *field = nullptr;
      if (!field_slice(block.data(), block.size(), f.offset, f.width, &field) ||
          !decode_scaled(field, f.width, f.width, sign, scale, &got))
        return fail(shape, "the written field does not read back", value);
      raw = std::llround(got / scale);
    }
    // Half a raw step, plus what a float loses.
    if (std::fabs(got + offset - value) > scale / 2 + std::fabs(value) * 1e-6)
      return fail(shape, "decode(encode(v)) is not v", value);
    if (step > scale * 0.999 && raw <= last)
      return fail(shape, "two steps write the same raw value", value);
    last = raw;
  }
  // Past the field: refused, never wrapped.
  const double low = sign ? -std::ldexp(1.0, 8 * f.width - 1) : 0.0;
  const double high = f.mask != 0 ? static_cast<double>(top) : std::ldexp(1.0, 8 * f.width - (sign ? 1 : 0)) - 1;
  for (const double raw : {low - 1, high + 1, std::nan(""), std::numeric_limits<double>::infinity()}) {
    uint8_t staged[4] = {};
    refusals++;
    if (encode_scaled(raw * scale, scale, sign, f.width, staged) && (f.mask == 0 || staged[0] <= top))
      return fail(shape, "a value outside the field is not refused", raw);
  }
}

void options(const std::string &shape, std::istringstream &in) {
  Field f{};
  in >> f.block >> f.offset >> f.width >> f.mask;
  uint32_t option = 0;
  while (in >> option) {
    uint8_t staged[4] = {};
    std::vector<uint8_t> block;
    uint32_t got = 0;
    values++;
    if (encode_raw_le(option, f.width, staged, sizeof(staged)) != f.width || !merge_ok(f, staged, &block))
      return fail(shape, "an option cannot be written alone", option);
    if (!extract_field(block.data(), block.size(), f.offset, f.width, f.mask, &got) || got != option)
      return fail(shape, "an option reads back as another", option);
  }
}
}  // namespace

int main() {
  std::string line;
  int shapes = 0;
  while (std::getline(std::cin, line)) {
    std::istringstream in(line);
    char kind = 0;
    in >> kind;
    shapes++;
    kind == 'N' ? number(line, in) : options(line, in);
  }
  std::printf("%s  %d write shapes, %" PRIu64 " values written and read back, %" PRIu64 " refused past the field\n",
              failures == 0 && shapes > 0 ? "ok" : "FAIL", shapes, values, refusals);
  if (cut != 0)
    std::printf("BOUNDED  %d shape(s) only up to %" PRIu64 " steps, where a float stops holding each one\n", cut,
                FLOAT_STEPS);
  return failures == 0 && shapes > 0 ? 0 : 1;
}
