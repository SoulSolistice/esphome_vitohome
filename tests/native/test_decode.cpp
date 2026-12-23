// Host-compiled unit tests for the pure decode/encode helpers in decode.h.
//
// These run on the build host (no ESPHome / VitoWiFi), exactly the logic that
// turns raw Optolink bytes into ESPHome state and back. Build & run from the
// repo root (the include is relative, so no -I is needed):
//   g++ -std=gnu++20 -Wall -Wextra -Werror -o /tmp/test_decode tests/native/test_decode.cpp
//   /tmp/test_decode
//
// The CI workflow compiles and runs this on every push.

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>

// Relative include so this compiles with a bare `g++ tests/native/test_decode.cpp`
// (no -I needed): the CI workflow invokes g++ without an include path.
#include "../../components/vitohome/decode.h"

using namespace esphome::vitohome;

static int g_failures = 0;
static int g_checks = 0;

#define CHECK(cond) \
  do { \
    ++g_checks; \
    if (!(cond)) { \
      ++g_failures; \
      std::printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
    } \
  } while (0)

static bool close_to(double a, double b, double eps = 1e-6) { return std::fabs(a - b) <= eps; }

// --- read_le ---------------------------------------------------------------
static void test_read_le() {
  const uint8_t one[] = {0x2A};
  CHECK(read_le(one, 1) == 0x2A);

  // Little-endian: data[1]<<8 | data[0].
  const uint8_t two[] = {0x34, 0x12};
  CHECK(read_le(two, 2) == 0x1234);

  const uint8_t four[] = {0x78, 0x56, 0x34, 0x12};
  CHECK(read_le(four, 4) == 0x12345678ULL);

  // Precision point: a 4-byte counter past 2**24 must read EXACTLY (this is
  // why decode happens in uint64/double rather than float32). 212,197,680 s
  // is the burner-seconds behind ~58943.8 h.
  const uint32_t secs = 212197680u;  // 0x0CA63DB0
  const uint8_t le[] = {0x30, 0xE1, 0xA5, 0x0C};
  CHECK(read_le(le, 4) == secs);
}

// --- sign_extend_le --------------------------------------------------------
static void test_sign_extend() {
  // 0xFFD8 as int16 == -40 (the frosty-morning case the old unsigned decode
  // would have shown as 65496).
  CHECK(sign_extend_le(0xFFD8u, 2) == -40);
  CHECK(sign_extend_le(0x0028u, 2) == 40);
  // 1-byte signed.
  CHECK(sign_extend_le(0xF3u, 1) == -13);
  CHECK(sign_extend_le(0x7Fu, 1) == 127);
  CHECK(sign_extend_le(0x80u, 1) == -128);
}

// --- decode_scaled ---------------------------------------------------------
static void test_decode_scaled() {
  double v = 0;

  // div10 signed: raw 0xFFD8 (-40) * 0.1 = -4.0 C.
  const uint8_t neg[] = {0xD8, 0xFF};
  CHECK(decode_scaled(neg, 2, 2, /*signed*/ true, 0.1, &v));
  CHECK(close_to(v, -4.0));

  // div10 signed positive: raw 200 * 0.1 = 20.0 C (log-confirmed Aussen/Kessel).
  const uint8_t pos[] = {0xC8, 0x00};
  CHECK(decode_scaled(pos, 2, 2, true, 0.1, &v));
  CHECK(close_to(v, 20.0));

  // sec2hour on a 4-byte counter: 212,197,680 / 3600 = 58943.8 h. The raw
  // value exceeds float32's exact range; decoding in double keeps it accurate.
  const uint8_t secs[] = {0x30, 0xE1, 0xA5, 0x0C};
  CHECK(decode_scaled(secs, 4, 4, false, 1.0 / 3600.0, &v));
  CHECK(close_to(v, 58943.8, 0.05));

  // noconv len 1: raw byte, unsigned.
  const uint8_t one[] = {0x4B};
  CHECK(decode_scaled(one, 1, 1, false, 1.0, &v));
  CHECK(close_to(v, 75.0));

  // Short payload -> false, *out untouched.
  v = 123.0;
  const uint8_t shortp[] = {0x01};
  CHECK(!decode_scaled(shortp, 1, 2, false, 1.0, &v));
  CHECK(close_to(v, 123.0));
}

// --- encode_raw_le (the enum/boolean write path) ---------------------------
// Shared by VitoSelect::control() and VitoSwitch::write_state(). The CLAMP is
// the load-bearing property: an over-long write-datapoint length must never let
// the caller memcpy past its 4-byte staging buffer.
static void test_encode_raw_le() {
  uint8_t buf[4];

  std::memset(buf, 0xEE, sizeof(buf));
  CHECK(encode_raw_le(0x01, 1, buf, sizeof(buf)) == 1);
  CHECK(buf[0] == 0x01 && buf[1] == 0xEE);

  std::memset(buf, 0xEE, sizeof(buf));
  CHECK(encode_raw_le(0xABCD, 2, buf, sizeof(buf)) == 2);
  CHECK(buf[0] == 0xCD && buf[1] == 0xAB && buf[2] == 0xEE);

  std::memset(buf, 0xEE, sizeof(buf));
  CHECK(encode_raw_le(0x12345678u, 4, buf, sizeof(buf)) == 4);
  CHECK(buf[0] == 0x78 && buf[1] == 0x56 && buf[2] == 0x34 && buf[3] == 0x12);

  // Clamped: a 9-byte datapoint length must write at most cap bytes.
  std::memset(buf, 0xEE, sizeof(buf));
  CHECK(encode_raw_le(0xFFFFFFFFu, 9, buf, sizeof(buf)) == 4);
  CHECK(buf[0] == 0xFF && buf[3] == 0xFF);

  // Bad arguments -> 0 ("do not transmit").
  CHECK(encode_raw_le(1, 0, buf, sizeof(buf)) == 0);
  CHECK(encode_raw_le(1, 1, nullptr, sizeof(buf)) == 0);
  CHECK(encode_raw_le(1, 1, buf, 0) == 0);

  // Round-trips against the read path the entities use.
  std::memset(buf, 0, sizeof(buf));
  encode_raw_le(0x00BEEF, 3, buf, sizeof(buf));
  CHECK(read_le(buf, 3) == 0x00BEEFu);
}

// --- encode_scaled (the write path; inverse of decode_scaled) --------------
static void test_encode_scaled() {
  uint8_t buf[4] = {0, 0, 0, 0};

  // Warmwassersolltemperatur: 50 C, scale 1.0, unsigned, len 1 -> 0x32.
  CHECK(encode_scaled(50.0, 1.0, false, 1, buf));
  CHECK(buf[0] == 0x32);

  // div10 slope: 3.5 -> raw 35 -> 0x23.
  CHECK(encode_scaled(3.5, 0.1, false, 1, buf));
  CHECK(buf[0] == 0x23);
  // 0.2 -> raw 2.
  CHECK(encode_scaled(0.2, 0.1, false, 1, buf));
  CHECK(buf[0] == 0x02);

  // Signed niveau: -13, scale 1.0, signed, len 1 -> 0xF3 (two's complement).
  CHECK(encode_scaled(-13.0, 1.0, true, 1, buf));
  CHECK(buf[0] == 0xF3);
  CHECK(encode_scaled(40.0, 1.0, true, 1, buf));
  CHECK(buf[0] == 0x28);

  // Range checks: unsigned len 1 max is 255.
  CHECK(!encode_scaled(300.0, 1.0, false, 1, buf));  // 300 > 255
  CHECK(!encode_scaled(-1.0, 1.0, false, 1, buf));   // negative, unsigned
  CHECK(!encode_scaled(128.0, 1.0, true, 1, buf));   // > int8 max 127
  CHECK(!encode_scaled(-129.0, 1.0, true, 1, buf));  // < int8 min -128

  // Round-trip: encode then decode returns the original (within rounding).
  CHECK(encode_scaled(21.0, 0.1, false, 1, buf));  // raw 210
  double back = 0;
  CHECK(decode_scaled(buf, 1, 1, false, 0.1, &back));
  CHECK(close_to(back, 21.0));

  // Non-finite and zero-scale are rejected.
  CHECK(!encode_scaled(std::nan(""), 1.0, false, 1, buf));
  CHECK(!encode_scaled(1.0, 0.0, false, 1, buf));

  // 2-byte unsigned boundary.
  CHECK(encode_scaled(65535.0, 1.0, false, 2, buf));
  CHECK(buf[0] == 0xFF && buf[1] == 0xFF);
  CHECK(!encode_scaled(65536.0, 1.0, false, 2, buf));

  // llround-domain guard: magnitudes at/beyond 2^32 must be rejected BEFORE
  // std::llround runs. Out of range, llround's result is UNSPECIFIED per C17
  // (glibc saturates to LLONG_MAX/MIN -- host-verified -- but another libm
  // may return an in-range value and transmit garbage). Not UBSan-detectable
  // (a libm call, not a language-level cast), so these return-value
  // assertions are the regression guard.
  CHECK(!encode_scaled(1e30, 1.0, false, 4, buf));   // absurd value
  CHECK(!encode_scaled(1.0, 1e-30, false, 4, buf));  // absurd scale
  CHECK(!encode_scaled(-1e30, 1.0, true, 4, buf));   // absurd negative
  // The guard moves no accept/reject boundary: the widest legal raw
  // (2^32 - 1, unsigned len 4) still encodes, and 2^32 is still rejected by
  // range, exactly as before.
  CHECK(encode_scaled(4294967295.0, 1.0, false, 4, buf));
  CHECK(buf[0] == 0xFF && buf[1] == 0xFF && buf[2] == 0xFF && buf[3] == 0xFF);
  CHECK(!encode_scaled(4294967296.0, 1.0, false, 4, buf));
}

// --- bcd_to_int ------------------------------------------------------------
static void test_bcd() {
  uint8_t out = 0;
  CHECK(bcd_to_int(0x25, &out) && out == 25);
  CHECK(bcd_to_int(0x09, &out) && out == 9);
  CHECK(bcd_to_int(0x00, &out) && out == 0);
  // Non-BCD nibbles fail (0xFF is the empty-slot fill).
  CHECK(!bcd_to_int(0xFF, &out));
  CHECK(!bcd_to_int(0x9A, &out));
  CHECK(!bcd_to_int(0xA0, &out));
}

// --- decode_datetime_bcd ---------------------------------------------------
static void test_datetime() {
  BcdDateTime dt{};

  // Slot: code byte then DateTimeBCD. 2026-03-15 14:30:45, weekday=2 (ignored).
  // [0]=code [1]=year-hi(0x20) [2]=year-lo(0x26) [3]=month(0x03)
  // [4]=day(0x15) [5]=weekday(0x02) [6]=hour(0x14) [7]=min(0x30) [8]=sec(0x45)
  const uint8_t slot[] = {0xD1, 0x20, 0x26, 0x03, 0x15, 0x02, 0x14, 0x30, 0x45};
  CHECK(decode_datetime_bcd(slot, sizeof(slot), 1, &dt));
  CHECK(dt.year == 2026);
  CHECK(dt.month == 3);
  CHECK(dt.day == 15);
  CHECK(dt.hour == 14);
  CHECK(dt.minute == 30);
  CHECK(dt.second == 45);

  // Empty slot (0xFF-filled after the code) -> false.
  const uint8_t empty[] = {0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  CHECK(!decode_datetime_bcd(empty, sizeof(empty), 1, &dt));

  // All-zero -> year 0, rejected by the >= 1990 plausibility guard.
  const uint8_t zero[] = {0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00};
  CHECK(!decode_datetime_bcd(zero, sizeof(zero), 1, &dt));

  // Valid BCD but impossible month (0x13 = 13) -> false.
  const uint8_t badmon[] = {0x00, 0x20, 0x26, 0x13, 0x15, 0x02, 0x14, 0x30, 0x45};
  CHECK(!decode_datetime_bcd(badmon, sizeof(badmon), 1, &dt));

  // Too short for offset+8 -> false.
  CHECK(!decode_datetime_bcd(slot, 5, 1, &dt));
}

// --- decode_masked_bit (Stage 1, unchanged) --------------------------------
static void test_masked_bit() {
  bool out = false;
  const uint8_t d[] = {0x00, 0x01, 0x80};
  CHECK(decode_masked_bit(d, 3, 1, 0x01, &out) && out == true);
  CHECK(decode_masked_bit(d, 3, 0, 0xFF, &out) && out == false);
  CHECK(decode_masked_bit(d, 3, 2, 0x80, &out) && out == true);
  CHECK(decode_masked_bit(d, 3, 2, 0x01, &out) && out == false);
  // Out-of-range offset -> false, *out untouched.
  out = true;
  CHECK(!decode_masked_bit(d, 3, 5, 0x01, &out));
  CHECK(out == true);
}

// --- decode_ascii (HexByte2AsciiByte) --------------------------------------
// --- bit fields (bit_mask) ---------------------------------------------------
// Exhaustive: every one of the 256 masks, every old byte, every field value up
// to one past the mask's capacity. Small enough to enumerate (36 contiguous
// masks x 256 x <= 257), so nothing is sampled.
static void test_bit_field() {
  // Contiguity against a brute-force reference: walk the bits, count runs.
  int contiguous = 0;
  for (unsigned m = 0; m < 256; ++m) {
    int runs = 0;
    bool in_run = false;
    for (int b = 0; b < 8; ++b) {
      const bool set = ((m >> b) & 1U) != 0;
      if (set && !in_run)
        ++runs;
      in_run = set;
    }
    const bool ref = runs == 1;
    CHECK(bit_mask_contiguous(static_cast<uint8_t>(m)) == ref);
    if (ref)
      ++contiguous;
  }
  CHECK(contiguous == 36);  // 8 + 7 + ... + 1 runs of length 1..8

  for (unsigned m = 1; m < 256; ++m) {
    const uint8_t mask = static_cast<uint8_t>(m);
    uint8_t probe = 0xEE;
    if (!bit_mask_contiguous(mask)) {
      // A gapped mask is refused by both helpers and writes nothing.
      CHECK(!extract_bit_field(0x5A, mask, &probe) && probe == 0xEE);
      CHECK(!merge_bit_field(0x5A, mask, 0, &probe) && probe == 0xEE);
      continue;
    }
    const uint8_t shift = bit_mask_shift(mask);
    const uint8_t max = bit_field_max(mask);
    CHECK(static_cast<uint8_t>(max << shift) == mask);  // shift/max describe the mask exactly
    for (unsigned old = 0; old < 256; ++old) {
      for (unsigned field = 0; field <= static_cast<unsigned>(max) + 1U; ++field) {
        uint8_t out = 0xEE;
        const bool ok = merge_bit_field(static_cast<uint8_t>(old), mask, field, &out);
        if (field > max) {
          // Over-wide: refused, never truncated into the field.
          CHECK(!ok && out == 0xEE);
          continue;
        }
        CHECK(ok);
        // Bits outside the mask come back exactly as read ...
        CHECK((out & static_cast<uint8_t>(~mask)) == (old & static_cast<uint8_t>(~mask)));
        // ... and the field reads back as written.
        uint8_t back = 0xEE;
        CHECK(extract_bit_field(out, mask, &back) && back == field);
      }
    }
  }
  CHECK(!bit_mask_contiguous(0));
  uint8_t probe = 0xEE;
  CHECK(!extract_bit_field(0xFF, 0, &probe) && probe == 0xEE);
  CHECK(!merge_bit_field(0xFF, 0, 0, &probe) && probe == 0xEE);
  CHECK(!extract_bit_field(0xFF, 0x0F, nullptr));
  CHECK(!merge_bit_field(0xFF, 0x0F, 0, nullptr));

  // Real bytes. Issue #21 (GWG_VBEM 0x2053 HW 0x01 SW 0x7A): EEPROM 0x0001 read
  // 0xA8 and 0x0002 read 0x91. Under the MSB-first masks the generator derives
  // from Vitosoft's BitPosition, both decode to the export's factory defaults
  // (ALZ): K06 = 10 -> 85 degC, K05 = 8 -> 75 degC, K08 = 9, K07 = 1 -> 8 K.
  uint8_t f = 0;
  CHECK(extract_bit_field(0xA8, 0xF0, &f) && f == 10);  // K06 Kesselmaximaltemperatur
  CHECK(extract_bit_field(0xA8, 0x0F, &f) && f == 8);   // K05 Vorlaufmaximaltemperatur HKB
  CHECK(extract_bit_field(0x91, 0xF0, &f) && f == 9);   // K08 NeigungKessel
  CHECK(extract_bit_field(0x91, 0x0F, &f) && f == 1);   // K07 Differenztemperatur
  // EEPROM 0x0005, eight coding flags; factory byte 0x62 (K16, K15, K11 set).
  // Setting K13 (0x08) must leave the other seven exactly as they were.
  uint8_t out = 0;
  CHECK(merge_bit_field(0x62, 0x08, 1, &out) && out == 0x6A);
  CHECK(merge_bit_field(0x6A, 0x08, 0, &out) && out == 0x62);
  // SPR30 (0x001E): factory 0x87, oben = high nibble 8, unten = low nibble 7.
  CHECK(merge_bit_field(0x87, 0xF0, 9, &out) && out == 0x97);
  CHECK(merge_bit_field(0x87, 0x0F, 3, &out) && out == 0x83);
  CHECK(!merge_bit_field(0x87, 0x0F, 16, &out));  // 16 does not fit a nibble
}

// --- whole-block read-modify-write (merge_block_field) ----------------------------
// Exhaustive over block 1..6 x every in-bounds (offset, width 1..4) x mask 0 and
// all 36 contiguous masks (width 1), on a fixed non-trivial old block. Oracles:
// every byte outside the field is copied unchanged; the field reads back; every
// invalid input is refused and writes nothing.
static void test_block_field() {
  uint8_t old[16];
  for (int i = 0; i < 16; ++i)
    old[i] = static_cast<uint8_t>(0xA5 ^ (i * 0x3B));
  const uint8_t patterns[][4] = {{0x00, 0x00, 0x00, 0x00}, {0xFF, 0xFF, 0xFF, 0xFF}, {0x12, 0x34, 0x56, 0x78}};
  for (uint8_t len = 1; len <= 6; ++len) {
    for (uint8_t off = 0; off < len; ++off) {
      for (uint8_t width = 1; width <= 4; ++width) {
        uint8_t out[16];
        if (off + width > len) {
          std::memset(out, 0xEE, sizeof(out));
          CHECK(!merge_block_field(old, len, off, width, 0, patterns[2], out) && out[0] == 0xEE);
          continue;
        }
        for (const auto &pat : patterns) {
          CHECK(merge_block_field(old, len, off, width, 0, pat, out));
          for (uint8_t i = 0; i < len; ++i) {
            if (i >= off && i < off + width)
              CHECK(out[i] == pat[i - off]);
            else
              CHECK(out[i] == old[i]);
          }
        }
        if (width != 1) {
          // A mask names bits of ONE byte: refused with any wider field.
          std::memset(out, 0xEE, sizeof(out));
          CHECK(!merge_block_field(old, len, off, width, 0x0F, patterns[0], out) && out[0] == 0xEE);
          continue;
        }
        for (unsigned m = 1; m < 256; ++m) {
          const uint8_t mask = static_cast<uint8_t>(m);
          if (!bit_mask_contiguous(mask))
            continue;
          for (unsigned v = 0; v <= static_cast<unsigned>(bit_field_max(mask)) + 1U; ++v) {
            // The staged field is one byte: for mask 0xFF "one past the
            // maximum" (256) is not representable, so there is no over-wide
            // case to test.
            if (v > 0xFF)
              continue;
            const uint8_t field = static_cast<uint8_t>(v);
            std::memset(out, 0xEE, sizeof(out));
            const bool ok = merge_block_field(old, len, off, 1, mask, &field, out);
            if (v > bit_field_max(mask)) {
              CHECK(!ok && out[0] == 0xEE);
              continue;
            }
            CHECK(ok);
            for (uint8_t i = 0; i < len; ++i) {
              if (i != off) {
                CHECK(out[i] == old[i]);
              } else {
                uint8_t back = 0;
                CHECK((out[i] & static_cast<uint8_t>(~mask)) == (old[i] & static_cast<uint8_t>(~mask)));
                CHECK(extract_bit_field(out[i], mask, &back) && back == v);
              }
            }
          }
        }
      }
    }
  }
  // Refusals: width 0 and 5, empty block, null pointers, a gapped mask.
  uint8_t out[16];
  std::memset(out, 0xEE, sizeof(out));
  CHECK(!merge_block_field(old, 4, 0, 0, 0, patterns[1], out) && out[0] == 0xEE);
  CHECK(!merge_block_field(old, 8, 0, 5, 0, patterns[1], out) && out[0] == 0xEE);
  CHECK(!merge_block_field(old, 0, 0, 1, 0, patterns[1], out) && out[0] == 0xEE);
  CHECK(!merge_block_field(nullptr, 2, 0, 1, 0, patterns[1], out));
  CHECK(!merge_block_field(old, 2, 0, 1, 0, nullptr, out));
  CHECK(!merge_block_field(old, 2, 0, 1, 0, patterns[1], nullptr));
  CHECK(!merge_block_field(old, 2, 0, 1, 0x0A, patterns[0], out) && out[0] == 0xEE);
  // In place: out may alias old.
  uint8_t inplace[3] = {0x11, 0x22, 0x33};
  const uint8_t f = 0x99;
  CHECK(merge_block_field(inplace, 3, 1, 1, 0, &f, inplace));
  CHECK(inplace[0] == 0x11 && inplace[1] == 0x99 && inplace[2] == 0x33);

  // The VScotHO1_72 Neptun block (0x7951: byte 0 = test output bit 0x01,
  // byte 1 = Drehzahl). Switching the output must keep byte 1; writing the
  // Drehzahl must keep byte 0. With a 1-byte write the device put our checksum
  // into byte 1 instead (design_notes SS5b).
  const uint8_t neptun[2] = {0x00, 0x05};
  uint8_t nb[2];
  const uint8_t on = 1;
  CHECK(merge_block_field(neptun, 2, 0, 1, 0x01, &on, nb) && nb[0] == 0x01 && nb[1] == 0x05);
  const uint8_t seven = 7;
  CHECK(merge_block_field(neptun, 2, 1, 1, 0, &seven, nb) && nb[0] == 0x00 && nb[1] == 0x07);
}

// --- the read-back after a merged write (check_read_back) ---------------------
static void test_read_back() {
  // The Neptun block again: the output bit 0x01 in byte 0 written, 00 05 -> 01 05.
  const uint8_t put[2] = {0x01, 0x05};
  const uint8_t same[2] = {0x01, 0x05};
  const uint8_t bit_off[2] = {0x00, 0x05};
  const uint8_t speed[2] = {0x01, 0x06};
  const uint8_t other_bit[2] = {0x03, 0x05};
  CHECK(check_read_back(same, put, 2, 0, 1, 0x01) == ReadBack::CONFIRMED);
  CHECK(check_read_back(bit_off, put, 2, 0, 1, 0x01) == ReadBack::FIELD_NOT_TAKEN);
  CHECK(check_read_back(speed, put, 2, 0, 1, 0x01) == ReadBack::OUTSIDE_CHANGED);
  CHECK(check_read_back(other_bit, put, 2, 0, 1, 0x01) == ReadBack::OUTSIDE_CHANGED);
  // The speed in byte 1 written, a whole byte: byte 0 is outside.
  CHECK(check_read_back(bit_off, put, 2, 1, 1, 0) == ReadBack::OUTSIDE_CHANGED);
  CHECK(check_read_back(speed, put, 2, 1, 1, 0) == ReadBack::FIELD_NOT_TAKEN);
  // Outside wins over the field: both differ.
  const uint8_t both[2] = {0x00, 0x06};
  CHECK(check_read_back(both, put, 2, 1, 1, 0) == ReadBack::OUTSIDE_CHANGED);
  // A 2-byte field at 1 in a 4-byte block, every single-bit flip.
  const uint8_t block[4] = {0x10, 0x20, 0x30, 0x40};
  for (uint8_t i = 0; i < 4; i++) {
    for (uint8_t bit = 0; bit < 8; bit++) {
      uint8_t got[4] = {0x10, 0x20, 0x30, 0x40};
      got[i] = static_cast<uint8_t>(got[i] ^ (1u << bit));
      const ReadBack want = i >= 1 && i < 3 ? ReadBack::FIELD_NOT_TAKEN : ReadBack::OUTSIDE_CHANGED;
      CHECK(check_read_back(got, block, 4, 1, 2, 0) == want);
    }
  }
}

static void test_ascii() {
  char buf[24];
  // "7426" as ASCII codes 0x37 0x34 0x32 0x36.
  const uint8_t s1[] = {0x37, 0x34, 0x32, 0x36};
  CHECK(decode_ascii(s1, 4, 4, buf, sizeof(buf)) == 4);
  CHECK(std::strcmp(buf, "7426") == 0);
  // NUL terminates: "AB\0CD" -> "AB".
  const uint8_t s2[] = {0x41, 0x42, 0x00, 0x43, 0x44};
  CHECK(decode_ascii(s2, 5, 5, buf, sizeof(buf)) == 2);
  CHECK(std::strcmp(buf, "AB") == 0);
  // Trailing spaces trimmed: "7E211   " -> "7E211".
  const uint8_t s3[] = {0x37, 0x45, 0x32, 0x31, 0x31, 0x20, 0x20, 0x20};
  CHECK(decode_ascii(s3, 8, 8, buf, sizeof(buf)) == 5);
  CHECK(std::strcmp(buf, "7E211") == 0);
  // Non-printable byte -> '?'.
  const uint8_t s4[] = {0x41, 0xFF, 0x42};
  CHECK(decode_ascii(s4, 3, 3, buf, sizeof(buf)) == 3);
  CHECK(std::strcmp(buf, "A?B") == 0);
  // Bad args: payload shorter than len, and out_cap too small.
  CHECK(decode_ascii(s1, 2, 4, buf, sizeof(buf)) == -1);
  CHECK(decode_ascii(s1, 4, 4, buf, 2) == -1);
}

// --- format_raw_dump -------------------------------------------------------
static void test_format_raw_dump() {
  char buf[160];

  // 2-byte little-endian: raw 0xBBAA = 48042 unsigned, -17494 signed.
  const uint8_t two[] = {0xAA, 0xBB};
  format_raw_dump(0x0800, two, 2, buf, sizeof(buf));
  CHECK(std::strcmp(buf, "0x0800: AA BB  u=48042 i=-17494") == 0);

  // 1-byte signed view: 0xFF -> u=255 i=-1.
  const uint8_t one[] = {0xFF};
  format_raw_dump(0x55D3, one, 1, buf, sizeof(buf));
  CHECK(std::strcmp(buf, "0x55D3: FF  u=255 i=-1") == 0);

  // 4-byte counter past the float32-exact range (2^24): exact in u64.
  // LE bytes 80 0A A3 0C = 0x0CA30A80 = 212011648 (>> 2^24 = 16777216).
  const uint8_t four[] = {0x80, 0x0A, 0xA3, 0x0C};
  format_raw_dump(0x08A7, four, 4, buf, sizeof(buf));
  CHECK(std::strcmp(buf, "0x08A7: 80 0A A3 0C  u=212011648 i=212011648") == 0);

  // 9-byte payload (error-history slot): hex only, no integer view (len > 8).
  const uint8_t nine[] = {0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x88, 0x99};
  format_raw_dump(0x7507, nine, 9, buf, sizeof(buf));
  CHECK(std::strcmp(buf, "0x7507: 11 22 33 44 55 66 77 88 99") == 0);

  // Truncation is safe: tiny buffer is NUL-terminated and never overruns.
  char tiny[8];
  const int n = format_raw_dump(0x0800, two, 2, tiny, sizeof(tiny));
  CHECK(n == static_cast<int>(sizeof(tiny)) - 1);
  CHECK(tiny[sizeof(tiny) - 1] == '\0');
  CHECK(std::strncmp(tiny, "0x0800:", 7) == 0);

  // Bad args fail soft.
  CHECK(format_raw_dump(0x0800, two, 2, nullptr, sizeof(buf)) == 0);
  CHECK(format_raw_dump(0x0800, two, 2, buf, 0) == 0);
}

// --- int_to_bcd (system-time set) ------------------------------------------
static void test_int_to_bcd() {
  uint8_t b = 0;
  CHECK(int_to_bcd(25, &b) && b == 0x25);
  CHECK(int_to_bcd(0, &b) && b == 0x00);
  CHECK(int_to_bcd(9, &b) && b == 0x09);
  CHECK(int_to_bcd(99, &b) && b == 0x99);
  CHECK(int_to_bcd(20, &b) && b == 0x20);  // century byte
  CHECK(!int_to_bcd(100, &b));             // out of one-byte BCD range
  // Round-trips against the decoder.
  for (uint8_t v = 0; v <= 99; v++) {
    uint8_t enc = 0, dec = 0;
    CHECK(int_to_bcd(v, &enc));
    CHECK(bcd_to_int(enc, &dec) && dec == v);
  }
}

// --- timebyte_to_hhmm / hhmm_to_timebyte -----------------------------------
static void test_timebyte() {
  uint8_t h = 0, m = 0, b = 0;
  // 06:00 = (6<<3)|0 = 0x30 ; 22:00 = (22<<3)|0 = 0xB0.
  CHECK(timebyte_to_hhmm(0x30, &h, &m) && h == 6 && m == 0);
  CHECK(timebyte_to_hhmm(0xB0, &h, &m) && h == 22 && m == 0);
  // 08:30 = (8<<3)|3 = 0x43 (3*10 = 30 min).
  CHECK(timebyte_to_hhmm(0x43, &h, &m) && h == 8 && m == 30);
  // Disabled sentinel (0xFF -> hour 31) and any hour >= 24 -> false.
  CHECK(!timebyte_to_hhmm(0xFF, &h, &m));
  CHECK(!timebyte_to_hhmm(0xC0, &h, &m));  // hour 24

  // Encode truncates the minute to the next-lower 10-minute step.
  CHECK(hhmm_to_timebyte(6, 0, &b) && b == 0x30);
  CHECK(hhmm_to_timebyte(6, 7, &b) && b == 0x30);   // 06:07 -> 06:00
  CHECK(hhmm_to_timebyte(6, 9, &b) && b == 0x30);   // 06:09 -> 06:00
  CHECK(hhmm_to_timebyte(8, 30, &b) && b == 0x43);  // exact
  CHECK(hhmm_to_timebyte(8, 35, &b) && b == 0x43);  // 08:35 -> 08:30
  CHECK(hhmm_to_timebyte(23, 50, &b) && b == 0xBD);
  CHECK(hhmm_to_timebyte(23, 55, &b) && b == 0xBD);  // 23:55 -> 23:50, never 24:00
  // Exactly 24:00 is encodable; the day parser restricts it to OFF times.
  CHECK(hhmm_to_timebyte(24, 0, &b) && b == 0xC0);
  // Invalid times must leave the output byte unchanged.
  CHECK(!hhmm_to_timebyte(24, 1, &b));
  CHECK(b == 0xC0);
  CHECK(!hhmm_to_timebyte(24, 10, &b));
  CHECK(b == 0xC0);
  CHECK(!hhmm_to_timebyte(25, 0, &b));
  CHECK(b == 0xC0);
  CHECK(!hhmm_to_timebyte(24, 0, nullptr));
  CHECK(!hhmm_to_timebyte(6, 60, &b));  // minute out of range
}

// --- decode_schaltzeiten_day / encode_schaltzeiten_day ---------------------
static void test_schaltzeiten_day() {
  char out[64];

  // One window 06:00-22:00, remaining pairs disabled (0xFF) -> trailing
  // disabled pairs trimmed.
  const uint8_t one[] = {0x30, 0xB0, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  CHECK(decode_schaltzeiten_day(one, sizeof(one), out, sizeof(out)) == 11);
  CHECK(std::strcmp(out, "06:00-22:00") == 0);

  // Two windows.
  const uint8_t two[] = {0x30, 0xB0, 0x43, 0x60, 0xFF, 0xFF, 0xFF, 0xFF};
  decode_schaltzeiten_day(two, sizeof(two), out, sizeof(out));
  CHECK(std::strcmp(out, "06:00-22:00 08:30-12:00") == 0);

  // Interior disabled pair keeps its slot as "--" (position preserved).
  const uint8_t gap[] = {0x30, 0xB0, 0xFF, 0xFF, 0x43, 0x60, 0xFF, 0xFF};
  decode_schaltzeiten_day(gap, sizeof(gap), out, sizeof(out));
  CHECK(std::strcmp(out, "06:00-22:00 -- 08:30-12:00") == 0);

  // All disabled -> empty string.
  const uint8_t none[] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  CHECK(decode_schaltzeiten_day(none, sizeof(none), out, sizeof(out)) == 0);
  CHECK(out[0] == '\0');

  // Short payload / bad args fail soft.
  CHECK(decode_schaltzeiten_day(one, 7, out, sizeof(out)) == -1);
  CHECK(decode_schaltzeiten_day(nullptr, 8, out, sizeof(out)) == -1);

  // A byte that is no time renders as "!XX" and is flagged; valid programs are
  // not. 0xFF as OFF behind an active ON (hour 31), minute code 6 (0x46), and
  // 24:00 with a minute (0xC1, hour 24 code 1).
  bool malformed = true;
  CHECK(decode_schaltzeiten_day(two, sizeof(two), out, sizeof(out), &malformed) > 0 && !malformed);
  const uint8_t bad_off[] = {0x40, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  decode_schaltzeiten_day(bad_off, sizeof(bad_off), out, sizeof(out), &malformed);
  CHECK(malformed && std::strcmp(out, "08:00-!FF") == 0);
  const uint8_t bad_min[] = {0x46, 0x60, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  decode_schaltzeiten_day(bad_min, sizeof(bad_min), out, sizeof(out), &malformed);
  CHECK(malformed && std::strcmp(out, "!46-12:00") == 0);
  const uint8_t bad_eod[] = {0x40, 0xC1, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  decode_schaltzeiten_day(bad_eod, sizeof(bad_eod), out, sizeof(out), &malformed);
  CHECK(malformed && std::strcmp(out, "08:00-!C1") == 0);
  // The rendering is rejected on write: it cannot be sent back unchanged.
  uint8_t keep[8] = {1, 2, 3, 4, 5, 6, 7, 8};
  CHECK(!encode_schaltzeiten_day("08:00-!FF", keep) && keep[0] == 1);

  // Encode mirrors decode.
  uint8_t buf[8];
  CHECK(encode_schaltzeiten_day("06:00-22:00", buf));
  CHECK(std::memcmp(buf, one, 8) == 0);

  CHECK(encode_schaltzeiten_day("06:00-22:00 08:30-12:00", buf));
  CHECK(std::memcmp(buf, two, 8) == 0);

  CHECK(encode_schaltzeiten_day("06:00-22:00 -- 08:30-12:00", buf));
  CHECK(std::memcmp(buf, gap, 8) == 0);

  // Empty / blank clears the whole day (all 0xFF).
  CHECK(encode_schaltzeiten_day("", buf));
  CHECK(std::memcmp(buf, none, 8) == 0);
  CHECK(encode_schaltzeiten_day("   ", buf));
  CHECK(std::memcmp(buf, none, 8) == 0);
  CHECK(encode_schaltzeiten_day(nullptr, buf));
  CHECK(std::memcmp(buf, none, 8) == 0);

  // Minutes round down to the 10-minute step, and the encoder says so.
  bool rounded = false;
  CHECK(encode_schaltzeiten_day("06:07-22:55", buf, &rounded));
  CHECK(buf[0] == 0x30 && buf[1] == 0xB5);  // 06:00 and 22:50
  CHECK(rounded);
  CHECK(encode_schaltzeiten_day("06:00-22:50", buf, &rounded) && !rounded);
  CHECK(encode_schaltzeiten_day("", buf, &rounded) && !rounded);

  // Single-digit hour accepted.
  CHECK(encode_schaltzeiten_day("6:00-9:30", buf));
  CHECK(buf[0] == 0x30 && buf[1] == 0x4B);

  // Round-trip: decode(encode(canonical)) == canonical for a mixed day.
  CHECK(encode_schaltzeiten_day("06:00-22:00 -- 08:30-12:00", buf));
  decode_schaltzeiten_day(buf, 8, out, sizeof(out));
  CHECK(std::strcmp(out, "06:00-22:00 -- 08:30-12:00") == 0);

  // Full-day interval: 24:00 is a valid end time.
  const uint8_t full_day[] = {0x00, 0xC0, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  CHECK(encode_schaltzeiten_day("00:00-24:00", buf));
  CHECK(std::memcmp(buf, full_day, 8) == 0);
  decode_schaltzeiten_day(buf, 8, out, sizeof(out));
  CHECK(std::strcmp(out, "00:00-24:00") == 0);

  // Operation until the end of the day.
  CHECK(encode_schaltzeiten_day("05:30-24:00", buf));
  CHECK(buf[0] == 0x2B && buf[1] == 0xC0);
  decode_schaltzeiten_day(buf, 8, out, sizeof(out));
  CHECK(std::strcmp(out, "05:30-24:00") == 0);

  // Equal times are accepted; 00:00-00:00 means always off.
  const uint8_t equal_times[] = {0x00, 0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  CHECK(encode_schaltzeiten_day("00:00-00:00", buf));
  CHECK(std::memcmp(buf, equal_times, 8) == 0);

  // Equal times are also accepted away from midnight.
  CHECK(encode_schaltzeiten_day("12:00-12:00", buf));
  CHECK(buf[0] == 0x60 && buf[1] == 0x60);

  // Compare encoded times after truncation to 10-minute steps.
  CHECK(encode_schaltzeiten_day("06:09-06:01", buf));
  CHECK(buf[0] == 0x30 && buf[1] == 0x30);

  // Seed a valid program. Rejected inputs must leave it unchanged.
  CHECK(encode_schaltzeiten_day("06:00-22:00", buf));
  CHECK(std::memcmp(buf, one, 8) == 0);

  // Reject reversed intervals, including after an already parsed valid pair.
  CHECK(!encode_schaltzeiten_day("22:00-06:00", buf));
  CHECK(std::memcmp(buf, one, 8) == 0);
  CHECK(!encode_schaltzeiten_day("06:00-22:00 22:00-06:00", buf));
  CHECK(std::memcmp(buf, one, 8) == 0);
  CHECK(!encode_schaltzeiten_day("22:00-06:00 06:00-22:00", buf));
  CHECK(std::memcmp(buf, one, 8) == 0);

  // Only exactly 24:00 is valid, and only as an end time.
  CHECK(!encode_schaltzeiten_day("05:30-24:01", buf));
  CHECK(std::memcmp(buf, one, 8) == 0);
  CHECK(!encode_schaltzeiten_day("05:30-24:10", buf));
  CHECK(std::memcmp(buf, one, 8) == 0);
  CHECK(!encode_schaltzeiten_day("24:00-24:00", buf));
  CHECK(std::memcmp(buf, one, 8) == 0);

  // Malformed input is rejected; buf is left unchanged (no torn write).
  // Seed buf to all 0xFF before checking rejected inputs.
  CHECK(encode_schaltzeiten_day("", buf));
  CHECK(!encode_schaltzeiten_day("06:00", buf));  // missing OFF
  CHECK(std::memcmp(buf, none, 8) == 0);
  CHECK(!encode_schaltzeiten_day("24:00-01:00", buf));  // invalid start time
  CHECK(std::memcmp(buf, none, 8) == 0);
  CHECK(!encode_schaltzeiten_day("06:00-22:00-23:00", buf));  // trailing garbage
  CHECK(std::memcmp(buf, none, 8) == 0);
  CHECK(!encode_schaltzeiten_day("aa:bb-cc:dd", buf));  // non-numeric
  CHECK(std::memcmp(buf, none, 8) == 0);
  CHECK(!encode_schaltzeiten_day("1-2-3-4-5", buf));  // five tokens
  CHECK(std::memcmp(buf, none, 8) == 0);
}

// --- clock helpers: civil_seconds / weekday / encode_datetime_bcd ----------
static void test_clock_helpers() {
  // civil_seconds matches a Unix epoch computed as plain wall-clock (no tz).
  BcdDateTime dt{};
  dt.year = 2026;
  dt.month = 6;
  dt.day = 28;
  dt.hour = 14;
  dt.minute = 30;
  dt.second = 45;
  CHECK(civil_seconds(dt) == 1782657045LL);

  // Weekday map: ESPHome sunday=1..saturday=7 -> device sunday=0..saturday=6
  // (strftime %w). Wednesday=3 is hardware-confirmed on 0x20CB.
  CHECK(device_weekday_from_esptime(1) == 0);  // Sunday
  CHECK(device_weekday_from_esptime(2) == 1);  // Monday
  CHECK(device_weekday_from_esptime(3) == 2);  // Tuesday
  CHECK(device_weekday_from_esptime(4) == 3);  // Wednesday
  CHECK(device_weekday_from_esptime(7) == 6);  // Saturday

  // Encode the 8-byte DateTimeBCD wire layout. 2026-06-28 14:30:45 is a Sunday
  // (weekday byte = 0 in the sunday=0 convention).
  uint8_t buf[8];
  CHECK(encode_datetime_bcd(2026, 6, 28, 0, 14, 30, 45, buf));
  const uint8_t want[] = {0x20, 0x26, 0x06, 0x28, 0x00, 0x14, 0x30, 0x45};
  CHECK(std::memcmp(buf, want, 8) == 0);

  // Round-trip against the decoder (which ignores the weekday byte).
  BcdDateTime back{};
  CHECK(decode_datetime_bcd(buf, 8, 0, &back));
  CHECK(back.year == 2026 && back.month == 6 && back.day == 28);
  CHECK(back.hour == 14 && back.minute == 30 && back.second == 45);

  // Out-of-range fields are rejected and leave buf untouched.
  uint8_t seed[8];
  std::memcpy(seed, want, 8);
  std::memcpy(buf, want, 8);
  CHECK(!encode_datetime_bcd(2026, 13, 28, 0, 14, 30, 45, buf));  // month 13
  CHECK(std::memcmp(buf, seed, 8) == 0);
  CHECK(!encode_datetime_bcd(2026, 6, 28, 8, 14, 30, 45, buf));  // weekday 8
  CHECK(std::memcmp(buf, seed, 8) == 0);
  CHECK(!encode_datetime_bcd(2026, 6, 28, 0, 24, 30, 45, buf));  // hour 24
}

// --- clock_weekday_base: the clock's own weekday convention --------------
static void test_clock_weekday_base() {
  // 2026-10-07 is a Wednesday: 0x03 counted from Sunday, 0x02 from Monday.
  uint8_t clock[] = {0x20, 0x26, 0x10, 0x07, 0x03, 0x12, 0x00, 0x00};
  WeekdayBase base = WeekdayBase::MONDAY_0;
  CHECK(clock_weekday_base(clock, 8, 0, &base));
  CHECK(base == WeekdayBase::SUNDAY_0_OR_MONDAY_1);  // a Wednesday cannot tell
  clock[4] = 0x02;
  CHECK(clock_weekday_base(clock, 8, 0, &base));
  CHECK(base == WeekdayBase::MONDAY_0);

  // A byte that fits neither (a clock never set) leaves *out alone.
  clock[4] = 0x05;
  base = WeekdayBase::SUNDAY_0;
  CHECK(!clock_weekday_base(clock, 8, 0, &base));
  CHECK(base == WeekdayBase::SUNDAY_0);
  clock[4] = 0x0A;  // not BCD
  CHECK(!clock_weekday_base(clock, 8, 0, &base));
  // Short or undecodable blocks, and a null out pointer.
  clock[4] = 0x03;
  CHECK(!clock_weekday_base(clock, 7, 0, &base));
  CHECK(!clock_weekday_base(clock, 8, 0, nullptr));
  const uint8_t empty[] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  CHECK(!clock_weekday_base(empty, 8, 0, &base));

  // Sunday and Saturday at the wrap: 2026-10-11 is a Sunday (0 / 6),
  // 2026-10-10 a Saturday (6 / 5).
  uint8_t sunday[] = {0x20, 0x26, 0x10, 0x11, 0x06, 0x08, 0x00, 0x00};
  CHECK(clock_weekday_base(sunday, 8, 0, &base) && base == WeekdayBase::MONDAY_0);
  uint8_t saturday[] = {0x20, 0x26, 0x10, 0x10, 0x06, 0x08, 0x00, 0x00};
  CHECK(clock_weekday_base(saturday, 8, 0, &base) && base == WeekdayBase::SUNDAY_0_OR_MONDAY_1);

  // Writing in the device's convention: ESPHome Wednesday is 4 (sunday=1).
  CHECK(device_weekday_from_esptime(4, WeekdayBase::SUNDAY_0) == 3);
  CHECK(device_weekday_from_esptime(4, WeekdayBase::MONDAY_0) == 2);
  CHECK(device_weekday_from_esptime(2, WeekdayBase::MONDAY_0) == 0);  // Monday
  CHECK(device_weekday_from_esptime(1, WeekdayBase::MONDAY_0) == 6);  // Sunday
  CHECK(device_weekday_from_esptime(7, WeekdayBase::MONDAY_0) == 5);  // Saturday

  // monday=1..sunday=7 (ISO). Hardware evidence on 0x20CB: the fault records
  // carry 0x07 for Sunday 2026-03-29, e.g. 0x7507 slot 1
  // `38:20:26:03:29:07:10:50:04` (code byte first, then the DateTimeBCD).
  const uint8_t record[] = {0x38, 0x20, 0x26, 0x03, 0x29, 0x07, 0x10, 0x50, 0x04};
  base = WeekdayBase::SUNDAY_0;
  CHECK(clock_weekday_base(record, 9, 1, &base) && base == WeekdayBase::MONDAY_1);
  // The 2026-10-11 Sunday as a clock: 07 is monday=1, 00 sunday=0, 06 monday=0.
  sunday[4] = 0x07;
  CHECK(clock_weekday_base(sunday, 8, 0, &base) && base == WeekdayBase::MONDAY_1);
  sunday[4] = 0x00;
  CHECK(clock_weekday_base(sunday, 8, 0, &base) && base == WeekdayBase::SUNDAY_0);
  // 7 on any other day fits nothing (Saturday 2026-10-10).
  saturday[4] = 0x07;
  base = WeekdayBase::MONDAY_0;
  CHECK(!clock_weekday_base(saturday, 8, 0, &base) && base == WeekdayBase::MONDAY_0);
  // Monday..Saturday a monday=1 clock reads like sunday=0 (today's 0x088E,
  // Monday 2026-10-26, read `20:26:10:26:01:15:30:15`), and both write the same.
  const uint8_t monday[] = {0x20, 0x26, 0x10, 0x26, 0x01, 0x15, 0x30, 0x15};
  CHECK(clock_weekday_base(monday, 8, 0, &base) && base == WeekdayBase::SUNDAY_0_OR_MONDAY_1);
  for (uint8_t dow = 2; dow <= 7; ++dow)
    CHECK(device_weekday_from_esptime(dow, WeekdayBase::MONDAY_1) == device_weekday_from_esptime(dow));
  CHECK(device_weekday_from_esptime(1, WeekdayBase::MONDAY_1) == 7);  // Sunday
  CHECK(device_weekday_from_esptime(2, WeekdayBase::MONDAY_1) == 1);  // Monday
  // ... and encodes: Sunday 2026-11-01 08:00:00 with weekday byte 0x07.
  uint8_t buf[8];
  CHECK(encode_datetime_bcd(2026, 11, 1, device_weekday_from_esptime(1, WeekdayBase::MONDAY_1), 8, 0, 0, buf));
  const uint8_t want[] = {0x20, 0x26, 0x11, 0x01, 0x07, 0x08, 0x00, 0x00};
  CHECK(std::memcmp(buf, want, 8) == 0);

  // The ambiguity is explicit (external review, 2026-10-28). It writes any day
  // but a Sunday exactly as both conventions do, and flags a Sunday as a guess.
  bool undecided = true;
  for (uint8_t dow = 2; dow <= 7; ++dow) {
    CHECK(device_weekday_from_esptime(dow, WeekdayBase::SUNDAY_0_OR_MONDAY_1, &undecided) ==
          device_weekday_from_esptime(dow, WeekdayBase::MONDAY_1));
    CHECK(!undecided);
  }
  CHECK(device_weekday_from_esptime(1, WeekdayBase::SUNDAY_0_OR_MONDAY_1, &undecided) == 0 && undecided);
  CHECK(device_weekday_from_esptime(1, WeekdayBase::MONDAY_1, &undecided) == 7 && !undecided);

  // The reviewed case: a monday=1 clock whose stale date is a Saturday (06),
  // corrected on a Sunday. The Saturday read cannot decide; an earlier Sunday
  // read (07) did, and is what the write follows: 7, not 0.
  const WeekdayBase ambiguous = WeekdayBase::SUNDAY_0_OR_MONDAY_1;
  CHECK(resolve_weekday_base(false, WeekdayBase::SUNDAY_0, true, ambiguous, true, WeekdayBase::MONDAY_1) ==
        WeekdayBase::MONDAY_1);
  CHECK(device_weekday_from_esptime(
            1, resolve_weekday_base(false, WeekdayBase::SUNDAY_0, true, ambiguous, true, WeekdayBase::MONDAY_1)) == 7);
  // A configured convention wins over everything.
  CHECK(resolve_weekday_base(true, WeekdayBase::MONDAY_1, true, WeekdayBase::SUNDAY_0, true, WeekdayBase::MONDAY_0) ==
        WeekdayBase::MONDAY_1);
  // A deciding read wins over what was learned.
  CHECK(resolve_weekday_base(false, WeekdayBase::SUNDAY_0, true, WeekdayBase::MONDAY_0, true, WeekdayBase::MONDAY_1) ==
        WeekdayBase::MONDAY_0);
  // Nothing decides: the ambiguity stays visible.
  CHECK(resolve_weekday_base(false, WeekdayBase::SUNDAY_0, true, ambiguous, false, WeekdayBase::SUNDAY_0) == ambiguous);
  CHECK(resolve_weekday_base(false, WeekdayBase::SUNDAY_0, false, WeekdayBase::SUNDAY_0, false,
                             WeekdayBase::SUNDAY_0) == ambiguous);

  CHECK(std::strcmp(weekday_base_name(WeekdayBase::MONDAY_1), "monday=1..sunday=7") == 0);
}

// --- RotateBytes: read_be / decode_scaled_be ------------------------------
static void test_rotate_bytes() {
  // Big-endian assembly is MSB-first: {0x12,0x34} -> 0x1234 (vs read_le 0x3412).
  const uint8_t two[] = {0x12, 0x34};
  CHECK(read_be(two, 2) == 0x1234);
  CHECK(read_le(two, 2) == 0x3412);  // sanity: the two differ
  const uint8_t one[] = {0x96};
  CHECK(read_be(one, 1) == 0x96);  // single byte identical to LE

  double v = 0;
  // GWG_Codierstecker_Kennziffer-style 2-byte unsigned coding number.
  CHECK(decode_scaled_be(two, 2, 2, false, 1.0, &v) && close_to(v, 4660.0));
  // Signed BE: {0xFF,0xD8} = 0xFFD8 = -40 as int16, scaled 0.1 -> -4.0.
  const uint8_t neg[] = {0xFF, 0xD8};
  CHECK(decode_scaled_be(neg, 2, 2, true, 0.1, &v) && close_to(v, -4.0));
  // Short payload rejected.
  CHECK(!decode_scaled_be(two, 1, 2, false, 1.0, &v));
}

// --- HexByte2UTF16Byte: decode_utf16 --------------------------------------
static void test_utf16() {
  char buf[64];
  // "Wohnzimmer" as UTF-16LE (ASCII chars, low byte then 0x00).
  const uint8_t s1[] = {0x57, 0, 0x6F, 0, 0x68, 0, 0x6E, 0, 0x7A, 0, 0x69, 0, 0x6D, 0, 0x6D, 0, 0x65, 0, 0x72, 0};
  CHECK(decode_utf16(s1, sizeof(s1), sizeof(s1), buf, sizeof(buf)) == 10);
  CHECK(std::strcmp(buf, "Wohnzimmer") == 0);

  // 0x0000 terminates; trailing garbage ignored.
  const uint8_t s2[] = {0x41, 0, 0x42, 0, 0x00, 0, 0x5A, 0};
  CHECK(decode_utf16(s2, sizeof(s2), sizeof(s2), buf, sizeof(buf)) == 2);
  CHECK(std::strcmp(buf, "AB") == 0);

  // 0xFFFF empty-slot fill TERMINATES; trailing space trimmed.
  const uint8_t s3[] = {0x48, 0, 0x4B, 0, 0x31, 0, 0x20, 0, 0xFF, 0xFF};
  CHECK(decode_utf16(s3, sizeof(s3), sizeof(s3), buf, sizeof(buf)) == 3);
  CHECK(std::strcmp(buf, "HK1") == 0);

  // Regression: the device pads with a BYTE run of 0xFF that need not be code-
  // unit aligned. Thirteen 0xFF then five 0x00 makes code unit 17 = 0x00FF.
  // Skipping fill instead of terminating on it published "HK1ÿ".
  // (VScotHO1_72, P300, 2026-07-10, full 42-byte read of 0x7360.)
  const uint8_t s3b[] = {0x48, 0, 0x4B, 0, 0x31, 0, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00, 0x00, 0x00};
  CHECK(decode_utf16(s3b, sizeof(s3b), sizeof(s3b), buf, sizeof(buf)) == 3);
  CHECK(std::strcmp(buf, "HK1") == 0);

  // Latin-1: 'ü' U+00FC -> UTF-8 0xC3 0xBC.
  const uint8_t s4[] = {0x42, 0, 0xFC, 0};
  CHECK(decode_utf16(s4, sizeof(s4), sizeof(s4), buf, sizeof(buf)) == 3);
  CHECK((unsigned char) buf[0] == 'B' && (unsigned char) buf[1] == 0xC3 && (unsigned char) buf[2] == 0xBC);

  // Odd byte length and short payload rejected.
  CHECK(decode_utf16(s1, sizeof(s1), 5, buf, sizeof(buf)) == -1);
  CHECK(decode_utf16(s1, 2, 4, buf, sizeof(buf)) == -1);
}

// --- Schaltzeiten interop with philippoo66 optolink-splitter ---------------
// Cross-checks the per-switch-point byte format against schedvdens / byte_to_hhmm
// in optolink-splitter/utils.py (hh = b>>3, mm = (b&7)*10, 0xFF = unused), so a
// program written here is byte-identical to what that project reads.
static void test_schaltzeiten_interop() {
  // byte_to_hhmm reference vectors (value -> "HH:MM").
  struct {
    uint8_t b;
    uint8_t h, m;
  } vec[] = {
      {0x00, 0, 0},    // 00:00
      {0x31, 6, 10},   // 49 -> 06:10
      {0x2D, 5, 50},   // 45 -> 05:50
      {0xB0, 22, 0},   // 176 -> 22:00
      {0xBD, 23, 50},  // 189 -> 23:50  (max valid; minute step 50 = low-3-bits 5)
  };
  for (auto &t : vec) {
    uint8_t h = 0, m = 0;
    timebyte_to_hhmm(t.b, &h, &m);
    CHECK(h == t.h && m == t.m);
    uint8_t enc = 0;
    CHECK(hhmm_to_timebyte(t.h, t.m, &enc) && enc == t.b);  // round-trip
  }
  CHECK(!timebyte_active(0xFF));  // 0xFF is the unused sentinel

  // A full day {ON=06:10, OFF=22:00} renders as schedvdens would print it.
  char out[48];
  const uint8_t day[] = {0x31, 0xB0, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  CHECK(decode_schaltzeiten_day(day, sizeof(day), out, sizeof(out)) == 11);
  CHECK(std::strcmp(out, "06:10-22:00") == 0);
}

// field_slice / extract_field: the shared read-side extraction of every entity.
static void test_extract_field() {
  const uint8_t block[] = {0x11, 0x22, 0x33, 0x44, 0x55, 0xA6};
  const uint8_t *f = nullptr;
  CHECK(field_slice(block, sizeof(block), -1, 2, &f) && f == block);     // no offset: from the start
  CHECK(field_slice(block, sizeof(block), 4, 2, &f) && f == block + 4);  // last two bytes
  CHECK(!field_slice(block, sizeof(block), 5, 2, &f));                   // one byte short
  CHECK(!field_slice(block, sizeof(block), -1, 7, &f));                  // whole datapoint longer than the answer
  CHECK(!field_slice(nullptr, 6, 0, 1, &f));
  CHECK(!field_slice(block, sizeof(block), 0, 0, &f));

  uint32_t v = 0;
  CHECK(extract_field(block, sizeof(block), 1, 2, 0, &v) && v == 0x3322);  // little-endian
  CHECK(extract_field(block, sizeof(block), -1, 1, 0, &v) && v == 0x11);
  CHECK(extract_field(block, sizeof(block), 0, 6, 0, &v) && v == 0x44332211);  // first four bytes only
  CHECK(extract_field(block, sizeof(block), 5, 1, 0xF0, &v) && v == 0x0A);     // high nibble of 0xA6
  CHECK(extract_field(block, sizeof(block), 5, 1, 0x06, &v) && v == 0x03);     // bits 1..2 of 0xA6
  v = 0x77;
  CHECK(!extract_field(block, sizeof(block), 5, 1, 0x05, &v) && v == 0x77);  // gapped mask: refused, untouched
  CHECK(!extract_field(block, sizeof(block), 6, 1, 0, &v));                  // past the end
}

// Climate setpoint byte: clamped to [min, max], rounded to the nearest degC.
static void test_setpoint_byte() {
  CHECK(setpoint_byte(21.0f, 3, 37) == 21);
  CHECK(setpoint_byte(21.4f, 3, 37) == 21);
  CHECK(setpoint_byte(21.5f, 3, 37) == 22);
  CHECK(setpoint_byte(1.0f, 3, 37) == 3);
  CHECK(setpoint_byte(-40.0f, 3, 37) == 3);
  CHECK(setpoint_byte(99.0f, 3, 37) == 37);
  CHECK(setpoint_byte(std::nanf(""), 3, 37) == 3);  // never a wrap; control() rejects NaN first
  CHECK(!setpoint_served(0xFF, 37));                // a heating circuit the unit does not have
  CHECK(setpoint_served(20, 37));
  CHECK(setpoint_served(40, 37));  // the unit's own, above the entity's range
  CHECK(setpoint_served(0xFF, 255));
}

int main() {
  test_read_le();
  test_sign_extend();
  test_decode_scaled();
  test_encode_scaled();
  test_encode_raw_le();
  test_bcd();
  test_int_to_bcd();
  test_timebyte();
  test_schaltzeiten_day();
  test_clock_helpers();
  test_clock_weekday_base();
  test_datetime();
  test_masked_bit();
  test_bit_field();
  test_block_field();
  test_read_back();
  test_ascii();
  test_rotate_bytes();
  test_utf16();
  test_schaltzeiten_interop();
  test_setpoint_byte();
  test_extract_field();
  test_format_raw_dump();

  std::printf("\n%d checks, %d failure(s)\n", g_checks, g_failures);
  return g_failures == 0 ? 0 : 1;
}
