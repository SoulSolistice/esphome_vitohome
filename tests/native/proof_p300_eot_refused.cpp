// The P300 exchange's next write after the device's 15 (optolink_p300.h,
// RESET, RESET_ACK, IDLE, KW_DROP, KW_ENQ), on a frozen clock. After its
// NACK a VScotHO1_72 sends one more 15 about 260 ms after the last byte it
// received, and loses what comes before it (2026-11-24). Pinned below:
//   A) a restart after a NACK: the EOT waits out the device's 15s, then
//      goes P300_QUIET_MS after the last; the read queued meanwhile answered
//      inside its watchdog;
//   B) bytes after a checksum error: the EOT P300_QUIET_MS after the last;
//   C) a 05 on the line does not hold the EOT back;
//   D) the KW detour: its EOT refused, again after P300_QUIET_MS, the
//      telegram on the 05;
//   E) a device that refuses every EOT: TIMEOUT 4 s after the first drop,
//      not later;
//   F) the telegram after a NACK waits until P300_QUIET_MS after the
//      device's last 15 and is answered;
//   G) the first telegram after the SYNC NACKed: once more P300_QUIET_MS
//      after the device's last 15, answered OK with retries 1, the facts
//      NACK and RETRY;
//   H) a NACK of a later telegram is the result, retries 0;
//   I) the keepalive's SYNC counts as one;
//   J) the second try NACKed too: NACK, retries 1.
//
// Built by build_and_run_protocols.sh.

#include <cstdio>
#include <vector>

#include "fake_optolink.h"
#include "kw_calls.h"

namespace optolink = esphome::vitohome::optolink;
using Engine = optolink::P300Exchange<FakeOptolink>;
using Bytes = std::vector<uint8_t>;
using optolink::OptolinkResult;

namespace {

int g_fail = 0;

void check(bool ok, const char *what) {
  std::printf("  %-66s %s\n", what, ok ? "ok" : "FAIL");
  if (!ok)
    ++g_fail;
}

struct Seen {
  int count = 0;
  OptolinkResult status = OptolinkResult::CONTINUE;
  Bytes data;
  uint8_t retries = 0;
  bool after_nack = false;
};

// The link facts.
struct Facts {
  std::vector<optolink::LinkFact> seen;
  static void emit(void *self, optolink::LinkTrace trace, uint8_t value, uint16_t) {
    if (trace == optolink::LinkTrace::FACT)
      static_cast<Facts *>(self)->seen.push_back(static_cast<optolink::LinkFact>(value));
  }
  optolink::LinkSink sink() { return optolink::LinkSink{&Facts::emit, this}; }
};

template<class E> void pump(E &e, int n = 8) {
  for (int i = 0; i < n; ++i)
    e.loop();
}

template<class E> void advance(E &e, uint32_t ms) {
  optolink::optolink_test_clock_advance(ms);
  pump(e);
}

template<class E> void watch(E &e, Seen &seen) {
  e.on_result([&seen](const optolink::Result &r) {
    ++seen.count;
    seen.status = r.status;
    seen.data.assign(r.data, r.data + (r.data != nullptr ? r.length : 0));
    seen.retries = r.retries;
    seen.after_nack = r.retry_after_nack;
  });
}

// EOT, ENQ, SYNC, ACK: the link in P300.
template<class E> bool handshake(E &e, FakeOptolink &io) {
  pump(e);
  const bool eot = io.written() == Bytes({0x04});
  io.clear_written();
  io.feed({0x05});
  pump(e);
  const bool sync = io.written() == Bytes({0x16, 0x00, 0x00});
  io.clear_written();
  io.feed({0x06});
  pump(e);
  io.clear_written();
  return eot && sync;
}

// The read of 0x00F8 as sent.
const Bytes kRead00F8 = {0x41, 0x05, 0x00, 0x01, 0x00, 0xF8, 0x04, 0x02};

// A read of 0x00F8 the device NACKs; its second try too, as the first
// telegram after the SYNC.
template<class E> bool nacked_read(E &e, FakeOptolink &io, Seen &seen) {
  const int before = seen.count;
  if (!kw_calls::read(e, 0x00F8, 4))
    return false;
  pump(e);
  const bool sent = io.written() == kRead00F8;
  io.clear_written();
  io.feed({0x15});
  pump(e);
  if (seen.count == before) {
    advance(e, optolink::P300_QUIET_MS);
    if (io.written() != kRead00F8)
      return false;
    io.clear_written();
    io.feed({0x15});
    pump(e);
  }
  return sent && seen.count == before + 1 && seen.status == OptolinkResult::NACK;
}

// The ACK and answer frame of a read of 0x5525, 2 bytes: 0A 00.
const Bytes kAnswer5525 = {0x06, 0x41, 0x07, 0x01, 0x01, 0x55, 0x25, 0x02, 0x0A, 0x00, 0x8F};
const Bytes kRead5525 = {0x41, 0x05, 0x00, 0x01, 0x55, 0x25, 0x02, 0x82};

// A read of 0x5525 answered.
template<class E> bool answered_read(E &e, FakeOptolink &io, Seen &seen) {
  const int before = seen.count;
  if (!kw_calls::read(e, 0x5525, 2))
    return false;
  pump(e);
  const bool sent = io.written() == kRead5525;
  io.clear_written();
  io.feed(kAnswer5525);
  pump(e);
  // The engine's 06 after the frame.
  io.clear_written();
  return sent && seen.count == before + 1 && seen.status == OptolinkResult::OK;
}

}  // namespace

int main() {
  optolink::optolink_test_clock_freeze();

  // --- A ------------------------------------------------------------------
  {
    FakeOptolink io;
    Engine e(&io);
    Seen seen;
    watch(e, seen);
    e.begin();
    check(handshake(e, io), "A: P300 link up");
    check(nacked_read(e, io, seen), "A: a read NACKed");
    e.begin();
    check(kw_calls::read(e, 0x5525, 2), "A: the next read queued at the restart");
    pump(e);
    check(io.written().empty(), "A: the restart's EOT waits out the NACK");
    advance(e, 34);
    io.feed({0x15});
    pump(e);
    advance(e, 255);
    io.feed({0x15});
    pump(e);
    advance(e, optolink::P300_QUIET_MS - 1);
    check(io.written().empty(), "A: no EOT before the quiet after the last 15");
    advance(e, 1);
    check(io.written() == Bytes({0x04}), "A: the EOT again after the quiet");
    io.clear_written();
    io.feed({0x06});
    pump(e);
    advance(e, 1900);
    io.feed({0x05});
    pump(e);
    check(io.written() == Bytes({0x16, 0x00, 0x00}), "A: SYNC on the 05");
    io.clear_written();
    io.feed({0x06});
    pump(e);
    check(io.written() == Bytes({0x41, 0x05, 0x00, 0x01, 0x55, 0x25, 0x02, 0x82}), "A: the read goes out");
    io.feed(kAnswer5525);
    pump(e);
    check(seen.count == 2 && seen.status == OptolinkResult::OK && seen.data == Bytes({0x0A, 0x00}),
          "A: answered OK, 2.5 s after it was queued");
  }

  // --- B ------------------------------------------------------------------
  {
    FakeOptolink io;
    Engine e(&io);
    Seen seen;
    watch(e, seen);
    e.begin();
    check(handshake(e, io), "B: P300 link up");
    check(kw_calls::read(e, 0x5525, 2), "B: read queued");
    pump(e);
    io.clear_written();
    Bytes bad = kAnswer5525;
    bad.back() = 0x00;
    io.feed(bad);
    pump(e);
    check(seen.count == 1 && seen.status == OptolinkResult::CRC, "B: checksum wrong: CRC");
    io.clear_written();
    advance(e, 100);
    io.feed({0x41, 0x07});
    pump(e);
    advance(e, optolink::P300_QUIET_MS - 1);
    check(io.written().empty(), "B: no EOT while the line is not quiet");
    advance(e, 1);
    check(io.written() == Bytes({0x04}), "B: the EOT P300_QUIET_MS after the last byte");
  }

  // --- C ------------------------------------------------------------------
  {
    FakeOptolink io;
    Engine e(&io);
    e.begin();
    io.feed({0x05});
    pump(e, 1);
    check(io.written() == Bytes({0x04}), "C: a 05 on the line: the EOT at once");
  }

  // --- D ------------------------------------------------------------------
  {
    FakeOptolink io;
    Engine e(&io);
    Seen seen;
    watch(e, seen);
    e.begin();
    check(handshake(e, io), "D: P300 link up");
    check(kw_calls::gfa_read(e, 0x4050, 1), "D: GFA read queued");
    pump(e);
    check(io.written() == Bytes({0x04}), "D: the detour's EOT");
    io.clear_written();
    advance(e, 258);
    io.feed({0x15});
    pump(e);
    advance(e, optolink::P300_QUIET_MS - 1);
    check(io.written().empty(), "D: refused: nothing before the quiet");
    advance(e, 1);
    check(io.written() == Bytes({0x04}), "D: the EOT again after the quiet");
    io.clear_written();
    io.feed({0x06});
    pump(e);
    advance(e, 1900);
    io.feed({0x05});
    pump(e);
    check(io.written() == Bytes({0x01, 0x6B, 0x40, 0x50, 0x01}), "D: the telegram on the 05");
    io.feed({0x24});
    pump(e);
    check(seen.count == 1 && seen.status == OptolinkResult::OK && seen.data == Bytes({0x24}), "D: answered OK");
  }

  // --- E ------------------------------------------------------------------
  {
    FakeOptolink io;
    Engine e(&io);
    Seen seen;
    watch(e, seen);
    e.begin();
    check(handshake(e, io), "E: P300 link up");
    check(kw_calls::gfa_read(e, 0x4050, 1), "E: GFA read queued");
    pump(e);
    io.clear_written();
    uint32_t elapsed = 0;
    int eots = 1;
    while (seen.count == 0 && elapsed < 10000) {
      advance(e, 258);
      elapsed += 258;
      io.feed({0x15});
      pump(e);
      for (uint32_t i = 0; i < optolink::P300_QUIET_MS && seen.count == 0; i += 10) {
        advance(e, 10);
        elapsed += 10;
      }
      if (!io.written().empty())
        ++eots;
      io.clear_written();
    }
    check(seen.count == 1 && seen.status == OptolinkResult::TIMEOUT, "E: refused every time: TIMEOUT");
    check(elapsed > optolink::P300_WATCHDOG_MS && elapsed <= optolink::P300_WATCHDOG_MS + 600,
          "E: at the watchdog from the first drop");
    check(eots > 2, "E: the EOT sent again each time");
  }

  // --- F ------------------------------------------------------------------
  {
    FakeOptolink io;
    Engine e(&io);
    Seen seen;
    watch(e, seen);
    e.begin();
    check(handshake(e, io), "F: P300 link up");
    check(nacked_read(e, io, seen), "F: a read NACKed");
    check(kw_calls::read(e, 0x5525, 2), "F: the next read queued at once");
    pump(e);
    check(io.written().empty(), "F: not sent into the device's 15s");
    advance(e, 7);
    io.feed({0x15});
    pump(e);
    advance(e, 255);
    io.feed({0x15});
    pump(e);
    advance(e, optolink::P300_QUIET_MS - 1);
    check(io.written().empty(), "F: nothing before the quiet after the last 15");
    advance(e, 1);
    check(io.written() == Bytes({0x41, 0x05, 0x00, 0x01, 0x55, 0x25, 0x02, 0x82}), "F: the read after the quiet");
    io.feed(kAnswer5525);
    pump(e);
    check(seen.count == 2 && seen.status == OptolinkResult::OK, "F: answered OK");
  }

  // --- G ------------------------------------------------------------------
  {
    FakeOptolink io;
    Engine e(&io);
    Seen seen;
    Facts facts;
    watch(e, seen);
    e.set_sink(facts.sink());
    e.begin();
    check(handshake(e, io), "G: P300 link up");
    check(kw_calls::read(e, 0x5525, 2), "G: the first read after the SYNC");
    pump(e);
    check(io.written() == kRead5525, "G: sent");
    io.clear_written();
    advance(e, 187);
    io.feed({0x15});
    pump(e);
    check(seen.count == 0, "G: NACKed: no result yet");
    advance(e, 260);
    io.feed({0x15});
    pump(e);
    advance(e, optolink::P300_QUIET_MS - 1);
    check(io.written().empty(), "G: nothing before the quiet after the last 15");
    advance(e, 1);
    check(io.written() == kRead5525, "G: the read again after the quiet");
    io.feed(kAnswer5525);
    pump(e);
    check(seen.count == 1 && seen.status == OptolinkResult::OK && seen.data == Bytes({0x0A, 0x00}), "G: answered OK");
    check(seen.retries == 1 && seen.after_nack, "G: retries 1, after a NACK");
    int nacks = 0;
    int retries = 0;
    for (const auto fact : facts.seen) {
      nacks += fact == optolink::LinkFact::NACK;
      retries += fact == optolink::LinkFact::RETRY;
    }
    check(nacks == 1 && retries == 1, "G: the facts NACK and RETRY");
  }

  // --- H ------------------------------------------------------------------
  {
    FakeOptolink io;
    Engine e(&io);
    Seen seen;
    watch(e, seen);
    e.begin();
    check(handshake(e, io), "H: P300 link up");
    check(answered_read(e, io, seen), "H: the first read after the SYNC answered");
    check(kw_calls::read(e, 0x00F8, 4), "H: the next read");
    pump(e);
    check(io.written() == kRead00F8, "H: sent");
    io.clear_written();
    io.feed({0x15});
    pump(e);
    check(seen.count == 2 && seen.status == OptolinkResult::NACK, "H: NACKed: the result at once");
    check(seen.retries == 0 && !seen.after_nack, "H: retries 0");
  }

  // --- I ------------------------------------------------------------------
  {
    FakeOptolink io;
    Engine e(&io);
    Seen seen;
    watch(e, seen);
    e.begin();
    check(handshake(e, io), "I: P300 link up");
    check(answered_read(e, io, seen), "I: a read answered");
    advance(e, optolink::P300_KEEPALIVE_MS + 1);
    check(io.written() == Bytes({0x16, 0x00, 0x00}), "I: the keepalive's SYNC");
    io.clear_written();
    io.feed({0x06});
    pump(e);
    check(nacked_read(e, io, seen), "I: the read after it NACKed, sent again, NACKed");
    check(seen.retries == 1 && seen.after_nack, "I: retries 1");
  }

  // --- J ------------------------------------------------------------------
  {
    FakeOptolink io;
    Engine e(&io);
    Seen seen;
    watch(e, seen);
    e.begin();
    check(handshake(e, io), "J: P300 link up");
    check(nacked_read(e, io, seen), "J: the first read after the SYNC NACKed twice");
    check(seen.count == 1 && seen.retries == 1 && seen.after_nack, "J: NACK, retries 1");
  }

  std::printf("p300 eot refused: %d failure(s)\n", g_fail);
  return g_fail == 0 ? 0 : 1;
}
