// GWG write access modes (2026-08-24).
//
// Background: nothing on a GWG unit is PHYSICAL-writable. Across all 22
// Vitosoft GWG device tokens the writable datapoints are EEPROM_WRITE (1082)
// and BE_WRITE (280) -- and zero PHYSICAL_WRITE. Since 0xC8 (PHYSICAL WRITE)
// was the only write TYPE byte this engine could emit before the mode table
// existed, that is the most likely reason no GWG write was confirmed anywhere
// before it, including openv issue #467.
//
// This proof pins:
//   (1) each access mode selects the documented WRITE TYPE byte;
//   (2) the two KMBUS modes, which have no write byte in the wiki table at all,
//       are REFUSED rather than silently downgraded to another mode;
//   (3) the default (2-argument-plus-data) write is byte-identical to the
//       single PHYSICAL frame this emitted before, so nothing regresses;
//   (4) the write frame layout matches write_eot_before_payload() -- the one
//       part of the GWG write frame with no evidence behind it, kept behind a
//       switch until a unit settles it;
//   (5) a write completes on one ack byte and is subject to the same
//       RESPONSE_TIMEOUT_MS deadline as a read, so an idle ENQ arriving ~1.2 s
//       later cannot pose as the ack (which is what #467's capture most likely
//       recorded);
//   (6) an EEPROM write carries the cell's complement pair and no length
//       byte, `01 AD ADDR ~V V 04`, under either layout, one cell per frame;
//       on the raw lane two bytes are the pair as given, `01 AD ADDR B0 B1 04`.
//
// Built with -DVITOHOME_PROTOCOL_GWG by build_and_run_protocols.sh.
#include <cstdio>
#include <vector>

#include "fake_optolink.h"
#include "gwg_calls.h"
#include "protocol_select.h"

using namespace esphome::vitohome;
using Engine = gwg_calls::Exchange<FakeOptolink>;

namespace {
int g_responses = 0;
int g_errors = 0;
optolink::OptolinkResult g_last_error = optolink::OptolinkResult::CONTINUE;
}  // namespace

static void pump(Engine &a, int n = 6) {
  for (int i = 0; i < n; ++i)
    a.loop();
}

int main() {
  // Before the engine is constructed, so its first _currentMillis sample and
  // every later one come from the same frozen clock.
  optolink::optolink_test_clock_freeze();

  FakeOptolink uart;
  Engine adapter(&uart);
  gwg_calls::wire(
      adapter, [](const uint8_t *, uint8_t, uint16_t) { g_responses++; },
      [](optolink::OptolinkResult e, uint16_t) {
        g_errors++;
        g_last_error = e;
      });
  adapter.begin();

  int failures = 0;
  auto check = [&failures](bool ok, const char *what) {
    std::printf("  %-56s %s\n", what, ok ? "ok" : "FAIL");
    if (!ok)
      failures++;
  };

  const uint8_t payload = 0x2A;

  // --- (3) the default write is unchanged -----------------------------------
  check(gwg_calls::write(adapter, 0x0053, &payload, 1), "write(addr, data, len) [3-arg] accepted");
  uart.feed({0x05});
  adapter.loop();
  const std::vector<uint8_t> want_physical = adapter.write_eot_before_payload()
                                                 ? std::vector<uint8_t>{0x01, 0xC8, 0x53, 0x01, 0x04, 0x2A}
                                                 : std::vector<uint8_t>{0x01, 0xC8, 0x53, 0x01, 0x2A, 0x04};
  check(uart.written() == want_physical, "3-arg write == PHYSICAL WRITE frame (unchanged)");
  uart.feed({0x00});  // ack
  pump(adapter);
  check(g_responses == 1 && g_errors == 0, "write completes on a single ack byte");
  uart.clear_written();

  // --- (5) the layout switch applies from the very next frame, so one session
  // can try both layouts against the same address. Both byte orders are
  // asserted explicitly, which pins the two candidate layouts themselves.
  {
    check(adapter.write_eot_before_payload() == optolink::GWG_DEFAULT_WRITE_EOT_BEFORE_PAYLOAD,
          "a new engine starts in the default layout");

    adapter.set_write_eot_before_payload(false);
    check(gwg_calls::write(adapter, 0x0053, &payload, 1), "layout=false: write accepted");
    uart.feed({0x05});
    adapter.loop();
    check(uart.written() == std::vector<uint8_t>({0x01, 0xC8, 0x53, 0x01, 0x2A, 0x04}),
          "layout=false -> payload BEFORE eot");
    uart.feed({0x00});
    pump(adapter);
    uart.clear_written();

    adapter.set_write_eot_before_payload(true);
    check(gwg_calls::write(adapter, 0x0053, &payload, 1), "layout=true: write accepted");
    uart.feed({0x05});
    adapter.loop();
    check(uart.written() == std::vector<uint8_t>({0x01, 0xC8, 0x53, 0x01, 0x04, 0x2A}),
          "layout=true -> eot BEFORE payload (dannerph)");
    uart.feed({0x00});
    pump(adapter);
    uart.clear_written();

    // Reads must be byte-identical under both layouts -- that is what makes it
    // safe to flip mid-session while a read-back verifies the write.
    adapter.set_write_eot_before_payload(true);
    check(gwg_calls::read(adapter, 0x0053, 1), "layout=true: read accepted");
    uart.feed({0x05});
    adapter.loop();
    const std::vector<uint8_t> read_true = uart.written();
    uart.feed({0x11});
    pump(adapter);
    uart.clear_written();

    adapter.set_write_eot_before_payload(false);
    check(gwg_calls::read(adapter, 0x0053, 1), "layout=false: read accepted");
    uart.feed({0x05});
    adapter.loop();
    check(uart.written() == read_true, "READ frame identical under both layouts");
    uart.feed({0x11});
    pump(adapter);
    uart.clear_written();

    adapter.set_write_eot_before_payload(optolink::GWG_DEFAULT_WRITE_EOT_BEFORE_PAYLOAD);
  }

  // --- (1) each writable mode selects the documented TYPE byte ---------------
  // Table source: openv wiki, Protokoll-GWG "Telegramm Typen" (write column),
  // cross-checked against dannerph/esphome_vitoconnect, which implements the
  // same six bytes. EEPROM and BE are the two that matter: Vitosoft marks every
  // writable GWG datapoint as one or the other.
  struct Case {
    optolink::GWGAccessMode mode;
    uint8_t expected_type;
    const char *name;
  };
  const Case cases[] = {
      {optolink::GWGAccessMode::PHYSICAL, 0xC8, "PHYSICAL -> 0xC8"},
      {optolink::GWGAccessMode::VIRTUAL, 0xC4, "VIRTUAL -> 0xC4"},
      {optolink::GWGAccessMode::EEPROM, 0xAD, "EEPROM -> 0xAD"},
      {optolink::GWGAccessMode::XRAM, 0xC3, "XRAM -> 0xC3"},
      {optolink::GWGAccessMode::PORT, 0x6D, "PORT -> 0x6D"},
      {optolink::GWGAccessMode::BE, 0x9D, "BE -> 0x9D"},
  };
  for (const auto &c : cases) {
    check(gwg_calls::write(adapter, 0x0021, &payload, 1, c.mode), c.name);
    uart.feed({0x05});
    adapter.loop();
    // (4) frame layout follows the switch; reads are identical under both.
    // EEPROM has its own layout, (6).
    std::vector<uint8_t> want = adapter.write_eot_before_payload()
                                    ? std::vector<uint8_t>{0x01, c.expected_type, 0x21, 0x01, 0x04, 0x2A}
                                    : std::vector<uint8_t>{0x01, c.expected_type, 0x21, 0x01, 0x2A, 0x04};
    if (c.mode == optolink::GWGAccessMode::EEPROM)
      want = {0x01, 0xAD, 0x21, 0xD5, 0x2A, 0x04};
    check(uart.written() == want, "  frame matches table + layout switch");
    uart.feed({0x00});
    pump(adapter);
    uart.clear_written();
  }

  // --- (2) KMBUS has no write byte: refuse, do not substitute ----------------
  // Both KMBUS modes are read-only in the wiki table. Refusing is a permanent
  // rejection (engine stays idle, nothing on the wire), NOT a silent fallback
  // to PHYSICAL -- which would write to a completely different register file.
  for (const auto mode : {optolink::GWGAccessMode::KMBUS_RAM, optolink::GWGAccessMode::KMBUS_EEPROM}) {
    check(!gwg_calls::write(adapter, 0x0001, &payload, 1, mode), "KMBUS write refused");
    check(!adapter.busy(), "  engine not busy after the refusal");
    check(uart.written().empty(), "  nothing written to the wire");
  }
  // ... while the same mode still READS fine.
  check(gwg_calls::read(adapter, 0x0001, 1, optolink::GWGAccessMode::KMBUS_EEPROM), "KMBUS read still accepted");
  uart.feed({0x05});
  adapter.loop();
  const std::vector<uint8_t> want_kmbus_read = {0x01, 0x43, 0x01, 0x01, 0x04};
  check(uart.written() == want_kmbus_read, "  KMBUS read frame unchanged");
  uart.feed({0x11});
  pump(adapter);
  uart.clear_written();

  // --- (6) EEPROM write: the complement pair, under either layout -----------
  // A VR20 (#35) stored the two bytes after ADDR as the pair: `01 AD 16 01 29 04`
  // read back 01:29, `01 AD 16 01 04 29` read back 01:04.
  {
    for (const bool eot_first : {false, true}) {
      adapter.set_write_eot_before_payload(eot_first);
      const uint8_t value = 0x28;
      check(gwg_calls::write(adapter, 0x0016, &value, 1, optolink::GWGAccessMode::EEPROM),
            eot_first ? "EEPROM write accepted (layout=true)" : "EEPROM write accepted (layout=false)");
      uart.feed({0x05});
      adapter.loop();
      check(uart.written() == std::vector<uint8_t>({0x01, 0xAD, 0x16, 0xD7, 0x28, 0x04}), "  01 AD 16 D7 28 04");
      uart.feed({0x00});
      pump(adapter);
      uart.clear_written();
    }
    adapter.set_write_eot_before_payload(optolink::GWG_DEFAULT_WRITE_EOT_BEFORE_PAYLOAD);
  }

  // The raw lane's type byte takes the same path.
  {
    const uint8_t value = 0x00;
    check(gwg_calls::telegram(adapter, 0xAD, 0x0016, 1, &value), "raw 0xAD telegram accepted");
    uart.feed({0x05});
    adapter.loop();
    check(uart.written() == std::vector<uint8_t>({0x01, 0xAD, 0x16, 0xFF, 0x00, 0x04}), "  01 AD 16 FF 00 04");
    uart.feed({0x00});
    pump(adapter);
    uart.clear_written();
  }

  // The raw lane's two bytes are the pair as given, nothing computed.
  {
    const uint8_t pair[2] = {0xFF, 0xFF};
    check(gwg_calls::telegram(adapter, 0xAD, 0x0016, 2, pair), "raw 0xAD telegram of two bytes accepted");
    uart.feed({0x05});
    adapter.loop();
    check(uart.written() == std::vector<uint8_t>({0x01, 0xAD, 0x16, 0xFF, 0xFF, 0x04}), "  01 AD 16 FF FF 04");
    uart.feed({0x00});
    pump(adapter);
    check(!adapter.busy(), "  completes on the ack");
    uart.clear_written();
  }

  // One cell per frame: a two-byte EEPROM write is refused, nothing goes out,
  // and so is a raw one of three bytes.
  {
    const uint8_t two[2] = {0x28, 0x29};
    check(!gwg_calls::write(adapter, 0x0016, two, 2, optolink::GWGAccessMode::EEPROM), "two-byte EEPROM write refused");
    check(!adapter.busy(), "  engine not busy after the refusal");
    check(uart.written().empty(), "  nothing written to the wire");
    const uint8_t three[3] = {0xD7, 0x28, 0x00};
    check(!gwg_calls::telegram(adapter, 0xAD, 0x0016, 3, three), "raw 0xAD telegram of three bytes refused");
    check(!adapter.busy() && uart.written().empty(), "  nothing written to the wire");
  }

  // --- (5) an unanswered write must TIMEOUT, not be acked by an idle ENQ -----
  // This is openv #467's capture read correctly: the unit was sent a physical
  // write, never answered, and the next idle ENQ (~1.2 s later) was taken for
  // the ack. The response deadline covers the write path too.
  const int responses_before = g_responses;
  const int errors_before = g_errors;
  check(gwg_calls::write(adapter, 0x0021, &payload, 1, optolink::GWGAccessMode::BE), "write accepted (silent device)");
  uart.feed({0x05});
  adapter.loop();
  std::printf("  (device ignores the write; idle ENQ arrives during the stall ...)\n");
  uart.feed({0x05});                           // the next idle ENQ, buffered while the host is busy
  optolink::optolink_test_clock_advance(400);  // the stall itself, past RESPONSE_TIMEOUT_MS
  pump(adapter);
  check(g_responses == responses_before, "idle ENQ is NOT accepted as a write ack");
  check(g_errors == errors_before + 1 && g_last_error == optolink::OptolinkResult::TIMEOUT,
        "unanswered write -> TIMEOUT");

  std::printf("gwg write access modes: %d failure(s)\n", failures);
  return failures == 0 ? 0 : 1;
}
