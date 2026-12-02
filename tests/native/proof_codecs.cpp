// The codecs (optolink_codec_*.h): what each builds or parses, as rules.
//
//   Rules        an exact frame per kind of telegram, the openv wiki's
//                examples where it has one, and each limit: accepted at it,
//                refused one past;
//   Round trips  every accepted P300 request parses back to its fields;
//                every accepted KW and GWG telegram reads back by position;
//                a stream of answers, broken frames and noise completes
//                exactly the well-formed answers, in order.
//
// Built by build_and_run_protocols.sh.

#include <cstdio>
#include <vector>

#include "optolink_codec_gwg.h"
#include "optolink_codec_kw.h"
#include "optolink_codec_p300.h"

namespace live = esphome::vitohome::optolink;
using Bytes = std::vector<uint8_t>;
using live::P300Parse;
using live::PacketType;

namespace {

int g_fail = 0;
long g_cases = 0;

void check(bool ok, const char *what) {
  std::printf("  %-70s %s\n", what, ok ? "ok" : "FAIL");
  if (!ok)
    ++g_fail;
}

// Checked silently, many times: only a failure prints.
void expect(bool ok, const char *what) {
  ++g_cases;
  if (ok)
    return;
  ++g_fail;
  if (g_fail <= 20)
    std::printf("  FAIL %s\n", what);
}

Bytes bytes(const live::Telegram &t) { return Bytes(t.bytes, t.bytes + t.length); }

constexpr uint8_t MAX = live::MAX_PAYLOAD;
uint8_t g_data[256];

// --- Rules ----------------------------------------------------------------

void kw_rules() {
  std::printf("-- KW --\n");
  live::Telegram t{};
  const uint8_t one[] = {0x01};
  check(live::kw_encode(0xF7, 0x5525, 2, nullptr, t) && bytes(t) == Bytes({0xF7, 0x55, 0x25, 0x02}) && !t.has_payload,
        "read 0x5525, 2 bytes: F7 55 25 02");
  check(live::kw_encode(0xF4, 0x2323, 1, one, t) && bytes(t) == Bytes({0xF4, 0x23, 0x23, 0x01, 0x01}) && t.has_payload,
        "write 01 to 0x2323: F4 23 23 01 01");
  check(live::kw_encode(0x6B, 0x0800, 2, nullptr, t) && bytes(t) == Bytes({0x6B, 0x08, 0x00, 0x02}) &&
            t.chain_gap_ms == live::KW_GFA_GAP_MS,
        "GFA read: 6B 08 00 02, KW_GFA_GAP_MS after an answer");
  check(live::kw_encode(0x31, 0x0001, 1, nullptr, t) && bytes(t) == Bytes({0x31, 0x00, 0x01, 0x01}) &&
            t.chain_gap_ms == 0,
        "any other TYPE byte as given, no gap");
  check(!live::kw_encode(0xF7, 0x5525, 0, nullptr, t) && t.length == 0, "length 0 refused");
  check(live::kw_encode(0xF4, 0x2000, MAX, g_data, t) && t.length == 4 + MAX, "a payload of MAX_PAYLOAD");
  check(!live::kw_encode(0xF4, 0x2000, MAX + 1, g_data, t), "  one byte more refused");
  check(live::kw_encode(0xF7, 0x2000, 255, nullptr, t) && t.length == 4,
        "a read of 255: four bytes whatever its length");

  uint8_t expect_n = 0;
  bool collect = false;
  check(live::KwCodec::prepare(live::make_request(live::Lane::KW, 0xF7, 0x10, MAX, nullptr), t, expect_n, collect) &&
            expect_n == MAX && !collect,
        "a read request of MAX_PAYLOAD waits for as many bytes");
  check(!live::KwCodec::prepare(live::make_request(live::Lane::KW, 0xF7, 0x10, MAX + 1, nullptr), t, expect_n, collect),
        "  one more refused: the answer would not fit");
  check(live::KwCodec::prepare(live::make_request(live::Lane::KW, 0xF4, 0x10, 2, g_data), t, expect_n, collect) &&
            expect_n == 1,
        "a write waits for one byte");
  check(!live::KwCodec::prepare(live::make_request(live::Lane::P300, 0x01, 0x10, 1, nullptr), t, expect_n, collect) &&
            !live::KwCodec::prepare(live::make_request(live::Lane::GWG, 0xCB, 0x10, 1, nullptr), t, expect_n, collect),
        "the P300 and GWG lanes refused");
  const uint8_t frame[] = {0x01, 0xF7, 0x08, 0x02, 0x02};
  check(live::KwCodec::prepare(live::make_frame(frame, 5, 0), t, expect_n, collect) && collect &&
            bytes(t) == Bytes(frame, frame + 5),
        "an open frame as given; answer length 0 collects until quiet");
  check(!live::KwCodec::prepare(live::make_frame(frame, 5, MAX + 1), t, expect_n, collect),
        "  an answer length past MAX_PAYLOAD refused");

  live::kw_encode(0xF4, 0x2323, 1, one, t);
  const uint8_t ack[] = {0x00};
  const uint8_t nak[] = {0x01};
  check(live::KwCodec::accept(t, ack, 1) == live::OptolinkResult::OK, "a write acknowledged 00: OK");
  check(live::KwCodec::accept(t, nak, 1) == live::OptolinkResult::DEVICE_ERROR, "  any other byte: DEVICE_ERROR");
  live::kw_encode(0xF7, 0x5525, 1, nullptr, t);
  check(live::KwCodec::accept(t, nak, 1) == live::OptolinkResult::OK, "a read answered 01: OK, the value");
}

void frame_rules(const char *family, uint8_t max) {
  std::printf("-- %s open frames --\n", family);
  live::Telegram t{};
  check(live::frame_encode(g_data, max, max, t) && bytes(t) == Bytes(g_data, g_data + max), "the longest as given");
  check(!live::frame_encode(g_data, static_cast<uint8_t>(max + 1), max, t), "  one byte more refused");
  check(!live::frame_encode(g_data, 0, max, t) && !live::frame_encode(nullptr, 1, max, t), "empty or no bytes refused");
}

void p300_rules() {
  std::printf("-- P300 requests --\n");
  live::Telegram t{};
  const uint8_t one[] = {0x01};
  const uint8_t two[] = {0x01, 0x02};
  const uint8_t aa[] = {0xAA};
  check(live::p300_encode(0x01, 0x5525, 2, nullptr, t) &&
            bytes(t) == Bytes({0x41, 0x05, 0x00, 0x01, 0x55, 0x25, 0x02, 0x82}) && !t.has_payload,
        "read 0x5525, 2 bytes: 41 05 00 01 55 25 02 82 (openv)");
  check(live::p300_function(t) == 0x01 && live::p300_address(t) == 0x5525, "  its function and address read back");
  check(live::p300_encode(0x02, 0x2323, 1, one, t) &&
            bytes(t) == Bytes({0x41, 0x06, 0x00, 0x02, 0x23, 0x23, 0x01, 0x01, 0x50}) && t.has_payload,
        "write 01 to 0x2323: 41 06 00 02 23 23 01 01 50");
  check(live::p300_encode(0x07, 0x0B80, 0, nullptr, t) &&
            bytes(t) == Bytes({0x41, 0x05, 0x00, 0x07, 0x0B, 0x80, 0x00, 0x97}) && t.has_payload,
        "a procedure call without a parameter: 41 05 00 07 0B 80 00 97");
  check(live::p300_encode(0x07, 0x0B80, 2, two, t) &&
            bytes(t) == Bytes({0x41, 0x07, 0x00, 0x07, 0x0B, 0x80, 0x02, 0x01, 0x02, 0x9E}),
        "  with 01 02: 41 07 00 07 0B 80 02 01 02 9E");
  check(live::p300_encode(0x05, 0x00F8, 4, nullptr, t) &&
            bytes(t) == Bytes({0x41, 0x05, 0x00, 0x05, 0x00, 0xF8, 0x04, 0x06}) && !t.has_payload,
        "an unnamed code without payload: like a read");
  check(live::p300_encode(0x05, 0x00F8, 1, aa, t) &&
            bytes(t) == Bytes({0x41, 0x06, 0x00, 0x05, 0x00, 0xF8, 0x01, 0xAA, 0xAE}) && t.has_payload,
        "  with one: like a write");
  check(!live::p300_encode(0x01, 0x5525, 0, nullptr, t) && t.length == 0, "a read of 0 refused");
  check(!live::p300_encode(0x02, 0x2323, 1, nullptr, t), "a write without its payload refused");
  check(!live::p300_encode(0x07, 0x0B80, 2, nullptr, t), "a procedure call of 2 without the parameter refused");
  check(live::p300_encode(0x02, 0x2000, MAX, g_data, t) && t.length == 8 + MAX, "a write of MAX_PAYLOAD");
  check(!live::p300_encode(0x02, 0x2000, MAX + 1, g_data, t), "  one byte more refused");
  check(live::p300_encode(0x01, 0x2000, 255, nullptr, t) && t.length == 8 && t.bytes[6] == 0xFF,
        "a read of 255: DL FF, the request eight bytes");
}

// The parser's results for `in`, CONTINUE left out.
std::vector<P300Parse> run(live::P300Parser &p, const Bytes &in) {
  std::vector<P300Parse> out;
  for (uint8_t b : in) {
    const P300Parse r = p.parse(b);
    if (r != P300Parse::CONTINUE)
      out.push_back(r);
  }
  return out;
}

bool completes(live::P300Parser &p, const Bytes &in) {
  return run(p, in) == std::vector<P300Parse>{P300Parse::COMPLETE};
}

bool fails(live::P300Parser &p, const Bytes &in, P300Parse how) { return run(p, in) == std::vector<P300Parse>{how}; }

Bytes payload(const live::P300Frame &f) { return Bytes(f.payload(), f.payload() + f.payload_length()); }

// 41 LL TT FC AH AL DL [payload] CS, LL and CS computed.
Bytes p300_frame(uint8_t type, uint8_t flags, uint16_t address, uint8_t dl, const Bytes &body) {
  Bytes f{0x41,  static_cast<uint8_t>(5 + body.size()), type,
          flags, static_cast<uint8_t>(address >> 8),    static_cast<uint8_t>(address),
          dl};
  f.insert(f.end(), body.begin(), body.end());
  uint8_t cs = 0;
  for (std::size_t i = 1; i < f.size(); ++i)
    cs = static_cast<uint8_t>(cs + f[i]);
  f.push_back(cs);
  return f;
}

void parser_rules() {
  std::printf("-- P300 answers --\n");
  {
    live::P300Parser p;
    check(completes(p, {0x06, 0x41, 0x07, 0x01, 0x01, 0x55, 0x25, 0x02, 0x07, 0x01, 0x8D}),
          "06 41 07 01 01 55 25 02 07 01 8D (openv): the 06 skipped, complete");
    const auto &f = p.frame();
    check(f.packet_type() == PacketType::RESPONSE && f.function_code() == 0x01 && f.address() == 0x5525 &&
              f.data_length() == 2 && payload(f) == Bytes({0x07, 0x01}) && f.data() != nullptr,
          "  a response to a read of 0x5525: 07 01");
  }
  {
    live::P300Parser p;
    check(completes(p, {0x41, 0x05, 0x01, 0x02, 0x23, 0x23, 0x01, 0x4F}) && p.frame().data() == nullptr &&
              p.frame().payload_length() == 0,
          "a write's answer 41 05 01 02 23 23 01 4F: no data");
    check(completes(p, {0x41, 0x06, 0x03, 0x01, 0x55, 0x25, 0x02, 0x05, 0x8B}) &&
              p.frame().packet_type() == PacketType::ERROR && payload(p.frame()) == Bytes({0x05}),
          "an error frame: its code 05, sized by LL");
    check(completes(p, {0x41, 0x08, 0x01, 0x07, 0x0B, 0x80, 0x00, 0x01, 0x02, 0x03, 0xA1}) &&
              payload(p.frame()) == Bytes({0x01, 0x02, 0x03}),
          "a procedure call's answer: sized by LL, DL 00");
    check(
        completes(p, {0x41, 0x07, 0x01, 0x21, 0x55, 0x25, 0x02, 0x07, 0x01, 0xAD}) && p.frame().function_code() == 0x01,
        "a message id in FC's high bits: function 01");
  }
  const Bytes unnamed = {0x41, 0x06, 0x01, 0x05, 0x00, 0xF8, 0x04, 0xAA, 0xB2};
  {
    live::P300Parser p;
    check(run(p, unnamed) == std::vector<P300Parse>{P300Parse::ERROR}, "an unnamed function code not asked for: ERROR");
    p.expect_function(0x05);
    check(completes(p, unnamed) && payload(p.frame()) == Bytes({0xAA}), "  asked for: complete, sized by LL");
    p.parse(0x41);
    p.parse(0x06);
    p.reset();
    check(completes(p, unnamed), "  a reset mid-frame: the next frame complete, the code still asked for");
  }
  {
    live::P300Parser p;
    check(fails(p, {0x41, 0x04}, P300Parse::ERROR), "LL 04: ERROR");
    check(completes(p, p300_frame(0x01, 0x01, 0x2000, MAX, Bytes(g_data, g_data + MAX))),
          "LL 5 + MAX_PAYLOAD: complete");
    check(fails(p, {0x41, static_cast<uint8_t>(6 + MAX)}, P300Parse::ERROR), "  one more: ERROR");
    check(fails(p, {0x41, 0x06, 0x04}, P300Parse::ERROR), "type 04: ERROR");
    check(fails(p, {0x41, 0x07, 0x01, 0x01, 0x55, 0x25, 0x03}, P300Parse::ERROR),
          "a read's answer with DL 3 and two bytes by LL: ERROR at DL");
    check(fails(p, {0x41, 0x07, 0x01, 0x01, 0x55, 0x25, 0x02, 0x07, 0x01, 0x8E}, P300Parse::CS_ERROR),
          "a checksum one off: CS_ERROR");
    check(completes(p, {0x41, 0x07, 0x01, 0x01, 0x55, 0x25, 0x02, 0x07, 0x01, 0x8D}), "  the next frame complete");
  }
}

void gwg_rules() {
  std::printf("-- GWG --\n");
  live::Telegram t{};
  const uint8_t seven[] = {0x07};
  const uint8_t cell[] = {0x29};
  check(live::gwg_encode(0xCB, 0x55, 2, nullptr, false, t) && bytes(t) == Bytes({0xCB, 0x55, 0x02, 0x04}) &&
            !t.has_payload,
        "read 0x55, 2 bytes: CB 55 02 04");
  check(live::gwg_encode(0xC8, 0x60, 1, seven, false, t) && bytes(t) == Bytes({0xC8, 0x60, 0x01, 0x07, 0x04}) &&
            t.has_payload,
        "write 07 to 0x60: C8 60 01 07 04");
  check(live::gwg_encode(0xC8, 0x60, 1, seven, true, t) && bytes(t) == Bytes({0xC8, 0x60, 0x01, 0x04, 0x07}),
        "  EOT first: C8 60 01 04 07");
  for (bool eot_first : {false, true}) {
    check(live::gwg_encode(0xAD, 0x16, 1, cell, eot_first, t) && bytes(t) == Bytes({0xAD, 0x16, 0xD6, 0x29, 0x04}),
          eot_first ? "  the same, EOT first" : "EEPROM write 29 to 0x16: AD 16 D6 29 04, the complement first");
  }
  check(!live::gwg_encode(0xAD, 0x16, 2, g_data, false, t), "  an EEPROM write of two bytes refused");
  check(live::gwg_eeprom_pair(0x16, 0x12, 0x34, t) && bytes(t) == Bytes({0xAD, 0x16, 0x12, 0x34, 0x04}),
        "a raw EEPROM pair as given: AD 16 12 34 04");
  check(!live::gwg_eeprom_pair(0x100, 0x12, 0x34, t), "  at 0x100 refused");
  check(!live::gwg_encode(0xCB, 0x55, 0, nullptr, false, t) && t.length == 0, "length 0 refused");
  check(live::gwg_encode(0xCB, 0xFF, 1, nullptr, false, t) && !live::gwg_encode(0xCB, 0x100, 1, nullptr, false, t),
        "address 0xFF taken, 0x100 refused");
  check(live::gwg_encode(0xC8, 0x10, MAX, g_data, false, t) && t.length == 4 + MAX, "a payload of MAX_PAYLOAD");
  check(!live::gwg_encode(0xC8, 0x10, MAX + 1, g_data, false, t), "  one byte more refused");
  check(live::gwg_encode(0xCB, 0x10, 255, nullptr, false, t) && t.length == 4, "a read of 255: four bytes");
  check(live::gwg_encode(0x31, 0x05, 1, nullptr, false, t) && bytes(t) == Bytes({0x31, 0x05, 0x01, 0x04}),
        "any TYPE byte as given");

  using M = live::GWGAccessMode;
  struct Mode {
    M mode;
    uint8_t read;
    uint8_t write;
  };
  // openv wiki, Protokoll-GWG, "Telegramm Typen"; no write for the KM-bus.
  constexpr Mode kModes[] = {
      {M::PHYSICAL, 0xCB, 0xC8}, {M::VIRTUAL, 0xC7, 0xC4}, {M::EEPROM, 0xAE, 0xAD},    {M::XRAM, 0xC5, 0xC3},
      {M::PORT, 0x6E, 0x6D},     {M::BE, 0x9E, 0x9D},      {M::KMBUS_RAM, 0x33, 0x00}, {M::KMBUS_EEPROM, 0x43, 0x00},
  };
  bool types = true;
  bool modes = true;
  for (const Mode &m : kModes) {
    types = types && live::gwgReadTypeByte(m.mode) == m.read && live::gwgWriteTypeByte(m.mode) == m.write &&
            live::gwgModeIsWritable(m.mode) == (m.write != 0);
    modes = modes && live::gwg_encode_mode(m.read, 0x10, 1, g_data, false, t) && t.length == 4 && !t.has_payload;
    if (m.write != 0) {
      modes = modes && !live::gwg_encode_mode(m.write, 0x10, 1, nullptr, false, t) &&
              live::gwg_encode_mode(m.write, 0x10, 1, g_data, false, t) && t.has_payload;
    }
  }
  check(types, "each access mode's read and write TYPE bytes");
  check(modes, "gwg_encode_mode(): a read without its payload, a write only with one");
  check(!live::gwg_encode_mode(0x31, 0x05, 1, nullptr, false, t), "  an unknown TYPE byte refused");
}

// --- Round trips ----------------------------------------------------------

constexpr uint16_t kAddresses[] = {0x0000, 0x0001, 0x00F8, 0x00FF, 0x0100, 0x5525, 0x7FFF, 0xFFFF};
const uint8_t *const kPayloads[] = {nullptr, g_data};

bool tail_is(const live::Telegram &t, uint8_t from, const uint8_t *data, uint8_t n) {
  for (uint8_t i = 0; i < n; ++i) {
    if (t.bytes[from + i] != data[i])
      return false;
  }
  return true;
}

void kw_round_trip() {
  const int before = g_fail;
  long accepted = 0;
  live::Telegram t{};
  for (unsigned type = 0; type < 256; ++type) {
    for (uint16_t address : kAddresses) {
      for (unsigned length = 0; length < 256; ++length) {
        for (const uint8_t *data : kPayloads) {
          const auto len = static_cast<uint8_t>(length);
          if (!live::kw_encode(static_cast<uint8_t>(type), address, len, data, t))
            continue;
          ++accepted;
          expect(t.bytes[0] == type && (t.bytes[1] << 8 | t.bytes[2]) == address && t.bytes[3] == len,
                 "KW: TT AH AL LEN read back");
          expect(t.has_payload == (data != nullptr) && t.length == 4 + (data != nullptr ? len : 0) &&
                     (data == nullptr || tail_is(t, 4, data, len)),
                 "KW: the payload read back");
        }
      }
    }
  }
  std::printf("    KW: %ld telegrams accepted\n", accepted);
  check(g_fail == before && accepted > 0, "KW: every accepted telegram reads back");
}

// A read request is header only to the parser, so one given a payload is left
// out.
void p300_round_trip() {
  const int before = g_fail;
  long accepted = 0;
  live::Telegram t{};
  for (unsigned function = 1; function < 0x20; ++function) {
    for (uint16_t address : kAddresses) {
      for (unsigned length = 0; length < 256; ++length) {
        for (const uint8_t *data : kPayloads) {
          const auto fc = static_cast<uint8_t>(function);
          const auto len = static_cast<uint8_t>(length);
          if (fc == 0x01 && data != nullptr)
            continue;
          if (!live::p300_encode(fc, address, len, data, t))
            continue;
          ++accepted;
          live::P300Parser p;
          p.expect_function(fc);
          expect(completes(p, bytes(t)), "P300: a request parses back complete");
          const auto &f = p.frame();
          const uint8_t n = t.has_payload ? len : 0;
          expect(f.packet_type() == PacketType::REQUEST && f.function_code() == fc && f.address() == address &&
                     f.data_length() == len && f.payload_length() == n && tail_is(t, 7, f.payload(), n),
                 "P300: its fields and payload");
        }
      }
    }
  }
  std::printf("    P300: %ld requests accepted\n", accepted);
  check(g_fail == before && accepted > 0, "P300: every accepted request parses back");
}

void gwg_round_trip() {
  const int before = g_fail;
  long accepted = 0;
  live::Telegram t{};
  live::Telegram m{};
  for (bool eot_first : {false, true}) {
    for (unsigned type = 0; type < 256; ++type) {
      for (uint16_t address : kAddresses) {
        for (unsigned length = 0; length < 256; ++length) {
          for (const uint8_t *data : kPayloads) {
            const auto ty = static_cast<uint8_t>(type);
            const auto len = static_cast<uint8_t>(length);
            const bool ok = live::gwg_encode(ty, address, len, data, eot_first, t);
            if (live::gwg_encode_mode(ty, address, len, data, eot_first, m)) {
              const bool write = live::isKnownGwgWriteType(ty);
              live::Telegram plain{};
              expect(live::gwg_encode(ty, address, len, write ? data : nullptr, eot_first, plain) &&
                         bytes(m) == bytes(plain),
                     "GWG: gwg_encode_mode() builds what gwg_encode() does");
            }
            if (!ok)
              continue;
            ++accepted;
            if (data != nullptr && ty == 0xAD) {
              expect(bytes(t) ==
                         Bytes({0xAD, static_cast<uint8_t>(address), static_cast<uint8_t>(~data[0]), data[0], 0x04}),
                     "GWG: an EEPROM write is the cell's pair");
              continue;
            }
            expect(t.bytes[0] == ty && t.bytes[1] == address && t.bytes[2] == len, "GWG: TT AD LEN read back");
            if (data == nullptr) {
              expect(t.length == 4 && t.bytes[3] == 0x04 && !t.has_payload, "GWG: a read ends in its EOT");
            } else {
              expect(t.length == 4 + len && t.has_payload && t.bytes[eot_first ? 3 : 3 + len] == 0x04 &&
                         tail_is(t, eot_first ? 4 : 3, data, len),
                     "GWG: the payload and the EOT where the layout puts it");
            }
          }
        }
      }
    }
  }
  std::printf("    GWG: %ld telegrams accepted\n", accepted);
  check(g_fail == before && accepted > 0, "GWG: every accepted telegram reads back");
  bool pairs = true;
  for (unsigned v = 0; v < 256; ++v) {
    const auto value = static_cast<uint8_t>(v);
    pairs = pairs && live::gwg_encode(0xAD, 0x16, 1, &value, false, t) &&
            static_cast<uint8_t>(t.bytes[2] + t.bytes[3]) == 0xFF && t.bytes[3] == value;
  }
  check(pairs, "GWG: every EEPROM value's pair sums to FF");
}

uint32_t g_rng = 1;
uint8_t next_byte() {
  g_rng = g_rng * 1103515245u + 12345u;
  return static_cast<uint8_t>(g_rng >> 16);
}
// A byte that cannot start a frame.
uint8_t quiet_byte() {
  const uint8_t b = next_byte();
  return b == 0x41 ? 0x40 : b;
}

// Answers of every kind with noise and broken frames between them. No 41
// where the parser skips, so each frame starts where it was put: the
// well-formed ones complete in order, each broken one fails once.
void parser_stream() {
  const int before = g_fail;
  long completes_seen = 0;
  long failures_seen = 0;
  static constexpr uint8_t kAnswers[][2] = {{0x01, 0x01}, {0x01, 0x02}, {0x01, 0x07}, {0x03, 0x01}, {0x02, 0x01}};
  for (int run_no = 0; run_no < 400; ++run_no) {
    Bytes in;
    std::vector<P300Parse> want;
    std::vector<Bytes> frames;
    for (int k = 0; k < 40; ++k) {
      const uint8_t kind = next_byte() % 8;
      const uint8_t pick = next_byte() % 5;
      const uint8_t type = kAnswers[pick][0];
      const uint8_t flags = kAnswers[pick][1];
      const uint16_t address = static_cast<uint16_t>(next_byte() << 8 | next_byte());
      const uint8_t n = next_byte() % (MAX + 1);
      Bytes body;
      for (uint8_t i = 0; i < n; ++i)
        body.push_back(next_byte());
      // A write's answer carries no payload; the others' DL counts it.
      const bool write_answer = flags == 0x02 && type == 0x01;
      if (write_answer)
        body.clear();
      const uint8_t dl = write_answer ? 1 : static_cast<uint8_t>(body.size());
      Bytes f = p300_frame(type, flags, address, dl, body);
      if (kind == 0) {
        for (uint8_t i = next_byte() % 6; i != 0; --i)
          in.push_back(quiet_byte());
        continue;
      }
      std::size_t fails_at = f.size();
      P300Parse how = P300Parse::COMPLETE;
      if (kind == 1) {
        f.back() = static_cast<uint8_t>(f.back() + 1);
        how = P300Parse::CS_ERROR;
      } else if (kind == 2) {
        f[1] = next_byte() % 5;
        fails_at = 2;
        how = P300Parse::ERROR;
      } else if (kind == 3) {
        f[2] = static_cast<uint8_t>(4 + next_byte() % 0xFC);
        fails_at = 3;
        how = P300Parse::ERROR;
      } else if (kind == 4 && type == 0x01 && flags == 0x01) {
        f[6] = static_cast<uint8_t>(f[6] + 1);
        fails_at = 7;
        how = P300Parse::ERROR;
      }
      for (std::size_t i = fails_at; i < f.size(); ++i) {
        if (f[i] == 0x41)
          f[i] = 0x40;
      }
      in.insert(in.end(), f.begin(), f.end());
      want.push_back(how);
      if (how == P300Parse::COMPLETE)
        frames.push_back(Bytes(f.begin() + 1, f.end() - 1));
    }
    live::P300Parser p;
    std::vector<P300Parse> got;
    std::vector<Bytes> completed;
    for (uint8_t b : in) {
      const P300Parse r = p.parse(b);
      if (r == P300Parse::CONTINUE)
        continue;
      got.push_back(r);
      ++(r == P300Parse::COMPLETE ? completes_seen : failures_seen);
      if (r == P300Parse::COMPLETE) {
        const auto &f = p.frame();
        Bytes c{static_cast<uint8_t>(f.length() - 1),   static_cast<uint8_t>(f.packet_type()), f.function_code(),
                static_cast<uint8_t>(f.address() >> 8), static_cast<uint8_t>(f.address()),     f.data_length()};
        const Bytes pl = payload(f);
        c.insert(c.end(), pl.begin(), pl.end());
        completed.push_back(c);
      }
    }
    expect(got == want, "P300 stream: each frame's result, in order");
    expect(completed == frames, "P300 stream: the completed frames are the well-formed ones");
  }
  std::printf("    P300: %ld answers complete, %ld broken frames refused\n", completes_seen, failures_seen);
  check(g_fail == before && completes_seen > 0 && failures_seen > 0,
        "P300: 400 streams of answers, broken frames and noise");
}

}  // namespace

int main() {
  for (std::size_t i = 0; i < sizeof(g_data); ++i)
    g_data[i] = static_cast<uint8_t>(i * 7 + 3);
  std::printf("== the codecs: rules ==\n");
  kw_rules();
  frame_rules("KW", live::KW_FRAME_MAX);
  p300_rules();
  parser_rules();
  gwg_rules();
  frame_rules("GWG", live::GWG_FRAME_MAX);
  std::printf("== the codecs: round trips ==\n");
  kw_round_trip();
  p300_round_trip();
  gwg_round_trip();
  parser_stream();
  std::printf("codecs: %ld round-trip checks, %d failure(s)\n", g_cases, g_fail);
  return g_fail == 0 ? 0 : 1;
}
