// GWG burst: reuse a still-valid sync instead of waiting for the device's next
// ENQ (2026-08-24). See GWG_BURST_WINDOW_MS (optolink_gwg.h).
//
// Why this exists: without bursting the poll rate is capped at one datapoint
// per ENQ interval, measured at 749-2070 ms (median 1229) on the 2026-08-23
// capture -- a 180-entity catalog becomes a multi-minute sweep. Two
// implementations ship the reuse (vogod's 1500 ms ENQ validity on KW,
// dannerph's GWG burst mode), and this engine's own VS1 sibling already does it
// on a 50 ms budget. It contradicts the openv wiki, which says to wait for the
// next 0x05, so the behaviour here is deliberately self-correcting.
//
// Pinned below:
//   (1) a queued request rides a fresh sync -- no ENQ needed;
//   (2) a real ENQ still wins when one is pending, and is never left buffered
//       where RECEIVE could read it as a payload;
//   (3) the window expires: past GWG_BURST_WINDOW_MS the link waits again;
//   (4) a TIMEOUT invalidates the sync, so the next request re-syncs properly
//       rather than riding a window we no longer trust;
//   (5) repeated burst failures disable bursting for the session, and a burst
//       success resets the counter;
//   (6) writes and the read-back that follows them ride the window as well --
//       bursting only ever removes a wait, it never adds one;
//   (9) a datapoint that never answers does NOT trip the fallback: a
//       burst-sent read that times out is retried once on a fresh ENQ, and
//       only an answer there counts as a burst failure (issue #35);
//  (10) bytes that arrive after the deadline are reported, not lost; a read
//       sent on an ENQ is retried on the next one as well;
//  (11) the response deadline can be lengthened at runtime for a test;
//  (12) the window ends where the device stops listening, about 100 ms
//       after its answer;
//  (13) a silent burst-sent read is reported when it is retried;
//  (14) a read sent on an ENQ and answered on its retry leaves bursting on.
//
// Built by build_and_run_protocols.sh.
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
}  // namespace

static void pump(Engine &a, int n = 6) {
  for (int i = 0; i < n; ++i)
    a.loop();
}

// One complete transaction that starts from a real ENQ. Leaves the engine with
// a freshly stamped sync window.
static void sync_and_complete(Engine &a, FakeOptolink &u, uint8_t addr, uint8_t value) {
  gwg_calls::read(a, addr, 1);
  u.feed({0x05});
  a.loop();
  u.feed({value});
  pump(a);
  u.clear_written();
}

// A confirmed burst failure: after a completed transaction, a burst-sent read
// of `addr` goes unanswered, and its retry on the next ENQ is answered.
static void burst_fails_enq_answers(Engine &a, FakeOptolink &u, uint8_t sync_addr, uint8_t addr) {
  sync_and_complete(a, u, sync_addr, 0x01);
  gwg_calls::read(a, addr, 1);
  pump(a);
  u.clear_written();
  optolink::optolink_test_clock_advance(400);  // past RESPONSE_TIMEOUT_MS (250)
  pump(a);
  u.feed({0x05});
  a.loop();
  u.feed({0x01});
  pump(a);
  u.clear_written();
}

// A datapoint that does not answer: burst-sent and on the retry's ENQ alike.
static void burst_and_enq_silent(Engine &a, FakeOptolink &u, uint8_t sync_addr, uint8_t addr) {
  sync_and_complete(a, u, sync_addr, 0x01);
  gwg_calls::read(a, addr, 1);
  pump(a);
  u.clear_written();
  optolink::optolink_test_clock_advance(400);
  pump(a);
  u.feed({0x05});
  a.loop();
  u.clear_written();
  optolink::optolink_test_clock_advance(400);
  pump(a);
}

int main() {
  // Before the engine is constructed, so its first _currentMillis sample and
  // every later one come from the same frozen clock.
  optolink::optolink_test_clock_freeze();

  FakeOptolink uart;
  Engine adapter(&uart);
  gwg_calls::wire(
      adapter, [](const uint8_t *, uint8_t, uint16_t) { g_responses++; },
      [](optolink::OptolinkResult, uint16_t) { g_errors++; });
  adapter.begin();

  int failures = 0;
  auto check = [&failures](bool ok, const char *what) {
    std::printf("  %-58s %s\n", what, ok ? "ok" : "FAIL");
    if (!ok)
      failures++;
  };

  // --- cold start: no sync yet, so there is nothing to ride -----------------
  check(gwg_calls::read(adapter, 0x006F, 1), "cold read accepted");
  pump(adapter);
  check(uart.written().empty(), "no sync yet -> nothing sent without an ENQ");
  uart.feed({0x05});
  adapter.loop();
  const std::vector<uint8_t> want6f = {0x01, 0xCB, 0x6F, 0x01, 0x04};
  check(uart.written() == want6f, "first request goes out on a real ENQ");
  uart.feed({0x26});
  pump(adapter);
  check(g_responses == 1, "first read completes");
  uart.clear_written();

  // --- (1) the next request rides the sync the completion re-stamped --------
  // This is the whole point: no ENQ is fed, and the frame still goes out.
  check(gwg_calls::read(adapter, 0x0070, 1), "second read accepted");
  pump(adapter);
  // Burst-sent, so no ENQ_ACK in front (burst_omits_enq_ack(), default true).
  const std::vector<uint8_t> want70 = {0xCB, 0x70, 0x01, 0x04};
  check(uart.written() == want70, "BURST: sent without waiting for an ENQ, no 0x01");
  uart.feed({0x5F});
  pump(adapter);
  check(g_responses == 2, "burst-sent read completes");
  uart.clear_written();

  // --- a whole chain runs back-to-back --------------------------------------
  const int before_chain = g_responses;
  for (uint8_t i = 0; i < 5; ++i) {
    gwg_calls::read(adapter, static_cast<uint8_t>(0x30 + i), 1);
    pump(adapter);
    uart.feed({static_cast<uint8_t>(0x40 + i)});
    pump(adapter);
  }
  check(g_responses == before_chain + 5, "5 further reads chain with no ENQ at all");
  check(g_errors == 0, "no errors during the chain");
  uart.clear_written();

  // --- (2) a real ENQ still wins, and is not left buffered ------------------
  // If a pending ENQ were ignored in favour of the burst path it would sit in
  // the buffer and RECEIVE would read it as the payload -- the misread this
  // engine exists to prevent. Feeding an ENQ and a payload together proves the
  // ENQ was consumed by INIT, not by RECEIVE.
  const int before_enq_case = g_responses;
  check(gwg_calls::read(adapter, 0x0071, 1), "read accepted (ENQ pending)");
  uart.feed({0x05});
  pump(adapter);
  const std::vector<uint8_t> want71 = {0x01, 0xCB, 0x71, 0x01, 0x04};
  check(uart.written() == want71, "request sent");
  uart.feed({0x2C});
  pump(adapter);
  check(g_responses == before_enq_case + 1 && g_errors == 0, "payload delivered, not the ENQ");
  uart.clear_written();

  // --- (3) the window expires ----------------------------------------------
  optolink::optolink_test_clock_advance(optolink::GWG_BURST_WINDOW_MS + 150);
  check(gwg_calls::read(adapter, 0x0072, 1), "read accepted after the window lapsed");
  pump(adapter);
  check(uart.written().empty(), "expired window -> waits for a real ENQ again");
  uart.feed({0x05});
  adapter.loop();
  check(!uart.written().empty(), "and sends once the ENQ arrives");
  uart.feed({0x21});
  pump(adapter);
  uart.clear_written();

  // --- (4) a TIMEOUT invalidates the sync ----------------------------------
  // After a failure we no longer know where the device's cadence is, so the
  // next request must NOT ride the window -- it re-syncs. A burst-sent read is
  // first retried on a fresh ENQ (see (9)); the TIMEOUT comes when the retry
  // goes unanswered too.
  const int errors_before = g_errors;
  check(gwg_calls::read(adapter, 0x0073, 1), "read accepted (device will stay silent)");
  pump(adapter);
  check(!uart.written().empty(), "sent (riding the sync from the previous completion)");
  uart.clear_written();
  optolink::optolink_test_clock_advance(400);  // past RESPONSE_TIMEOUT_MS (250)
  pump(adapter);
  check(g_errors == errors_before, "burst-sent read unanswered -> no TIMEOUT yet");
  check(uart.written().empty(), "  the retry waits for an ENQ (the sync is gone)");
  uart.feed({0x05});
  adapter.loop();
  const std::vector<uint8_t> want73 = {0x01, 0xCB, 0x73, 0x01, 0x04};
  check(uart.written() == want73, "  and goes out on it, with the 0x01");
  uart.clear_written();
  optolink::optolink_test_clock_advance(400);
  pump(adapter);
  check(g_errors == errors_before + 1, "silent device -> TIMEOUT after the retry");
  check(gwg_calls::read(adapter, 0x0074, 1), "next read accepted");
  pump(adapter);
  check(uart.written().empty(), "TIMEOUT invalidated the sync -> waits for an ENQ");
  uart.feed({0x05});
  adapter.loop();
  check(!uart.written().empty(), "and sends on the fresh ENQ");
  uart.feed({0x11});
  pump(adapter);
  uart.clear_written();

  // --- (6) writes and the post-write read-back ride the window too ----------
  // The hub is single-in-flight and writes preempt reads
  // (VitoHomeComponent::dispatch_next_), so a user write is queued the moment
  // the current transaction finishes. Without bursting it would then wait for
  // the device's next ENQ -- 749-2070 ms on the capture -- and the read-back
  // that confirms it would wait for the one after that. Bursting removes both
  // waits: nothing here feeds an ENQ, and the write goes out on the sync the
  // preceding read stamped, the read-back on the sync the write stamped.
  // Bursting only ever removes a wait; there is no batching or hold-back
  // anywhere, so it cannot delay either direction.
  {
    const int before_write = g_responses;
    const uint8_t payload[] = {0x2A};
    check(gwg_calls::write(adapter, 0x0076, payload, 1), "write accepted");
    pump(adapter);
    const std::vector<uint8_t> want_write = {0xC8, 0x76, 0x01, 0x2A, 0x04};
    check(uart.written() == want_write, "BURST: write sent without waiting for an ENQ");
    uart.clear_written();
    uart.feed({0x00});  // GWG answers a write with a single ack byte
    pump(adapter);
    check(g_responses == before_write + 1, "write acked");

    // The read-back the hub issues from handle_write_response().
    check(gwg_calls::read(adapter, 0x0076, 1), "read-back accepted");
    pump(adapter);
    const std::vector<uint8_t> want_readback = {0xCB, 0x76, 0x01, 0x04};
    check(uart.written() == want_readback, "BURST: read-back rides the write's own sync");
    uart.clear_written();
    uart.feed({0x2A});
    pump(adapter);
    check(g_responses == before_write + 2, "read-back completes");
    check(g_errors == errors_before + 1, "no new errors across write + read-back");
  }

  // --- (5) repeated burst failures disable bursting ------------------------
  // BURST_FAILURES_BEFORE_FALLBACK consecutive burst-sent requests going
  // unanswered -- each one answered when retried on an ENQ -- means this unit
  // does not honour the reuse (the wiki may simply be right about it), so the
  // engine gives up on bursting for good.
  std::printf("  (driving %u consecutive burst failures ...)\n", static_cast<unsigned>(optolink::GWG_BURST_FAILURES));
  for (uint8_t i = 0; i < optolink::GWG_BURST_FAILURES; ++i)
    burst_fails_enq_answers(adapter, uart, static_cast<uint8_t>(0x50 + i), static_cast<uint8_t>(0x60 + i));
  // Bursting is now off: even with a fresh sync, the engine waits for an ENQ.
  sync_and_complete(adapter, uart, 0x006F, 0x26);
  check(gwg_calls::read(adapter, 0x0075, 1), "read accepted after burst fallback");
  pump(adapter);
  check(uart.written().empty(), "burst disabled -> waits for an ENQ despite a fresh sync");
  uart.feed({0x05});
  adapter.loop();
  check(!uart.written().empty(), "still works, just one telegram per ENQ");
  uart.feed({0x33});
  pump(adapter);

  // --- (7) the fallback notifies the hub, exactly once ---------------------
  // Until 2026-10-10 the fallback above happened in total silence: the
  // engine's optolink_log_w() is compiled out unless VITOHOME_DEBUG_OPTOLINK
  // is defined, so no logger level could surface it. A hardware capture hit
  // the fallback after two reads and the operator was never told the poll
  // ceiling had dropped. The callback is what the hub logs from, so the thing
  // worth pinning is that it fires -- and that it fires ONCE, not on every
  // subsequent timeout.
  //
  // Fresh engine: the one above has already latched _burstDisabled.
  {
    FakeOptolink u2;
    Engine a2(&u2);
    int fallbacks = 0;
    unsigned reported = 0;
    gwg_calls::wire(a2, [](const uint8_t *, uint8_t, uint16_t) {}, [](optolink::OptolinkResult, uint16_t) {});
    a2.on_burst_fallback([&](uint8_t n) {
      fallbacks++;
      reported = n;
    });
    a2.begin();

    for (uint8_t i = 0; i < optolink::GWG_BURST_FAILURES; ++i)
      burst_fails_enq_answers(a2, u2, static_cast<uint8_t>(0x50 + i), static_cast<uint8_t>(0x60 + i));
    check(fallbacks == 1, "burst fallback notified the hub");
    check(reported == optolink::GWG_BURST_FAILURES, "  reported the failure count");

    // Drive more failures; _burstDisabled is latched, so no second callback.
    for (int i = 0; i < 3; ++i) {
      sync_and_complete(a2, u2, static_cast<uint8_t>(0x80 + i), 0x01);
      gwg_calls::read(a2, static_cast<uint8_t>(0x90 + i), 1);
      pump(a2);
      optolink::optolink_test_clock_advance(400);
      pump(a2);
    }
    check(fallbacks == 1, "  and only once, however many follow");
  }

  // --- (8) burst_omits_enq_ack(): the leading 0x01 on a burst-sent request --
  // Frame byte 0 is ENQ_ACK, the reply to the device's 0x05 rather than part of
  // the request, so a request sent inside an already-open window omits it by
  // default (design_notes.md, "Bursting").
  //
  // Pinned here: the flag changes the burst frame and NOTHING else. An
  // ENQ-paced request keeps the 0x01 under both settings -- it is a genuine
  // acknowledgement there -- so flipping this can only ever affect a frame
  // that answers no ENQ.
  {
    for (const bool omit : {false, true}) {
      FakeOptolink u3;
      Engine a3(&u3);
      check(a3.burst_omits_enq_ack() == optolink::GWG_DEFAULT_BURST_OMITS_ENQ_ACK,
            "a new engine starts with the default (omit)");
      a3.set_burst_omits_enq_ack(omit);
      gwg_calls::wire(a3, [](const uint8_t *, uint8_t, uint16_t) {}, [](optolink::OptolinkResult, uint16_t) {});
      a3.begin();

      // ENQ-paced: the ACK is real, so it is present either way.
      gwg_calls::read(a3, 0x006F, 1);
      u3.feed({0x05});
      a3.loop();
      const std::vector<uint8_t> enq_paced = {0x01, 0xCB, 0x6F, 0x01, 0x04};
      check(u3.written() == enq_paced,
            omit ? "omit=1: ENQ-paced read keeps the 0x01" : "omit=0: ENQ-paced read keeps the 0x01");
      u3.clear_written();
      u3.feed({0x26});
      pump(a3);

      // Burst-sent: no ENQ answered, so the 0x01 is dropped under omit=true.
      gwg_calls::read(a3, 0x0070, 1);
      pump(a3);
      const std::vector<uint8_t> with_ack = {0x01, 0xCB, 0x70, 0x01, 0x04};
      const std::vector<uint8_t> without = {0xCB, 0x70, 0x01, 0x04};
      check(u3.written() == (omit ? without : with_ack),
            omit ? "omit=1: burst read drops the 0x01" : "omit=0: burst read keeps the 0x01");
      u3.clear_written();
      u3.feed({0x5F});
      pump(a3);

      // And the same for a write, payload intact under both settings.
      const uint8_t payload[] = {0x2A};
      gwg_calls::write(a3, 0x0076, payload, 1);
      pump(a3);
      const std::vector<uint8_t> w_ack = {0x01, 0xC8, 0x76, 0x01, 0x2A, 0x04};
      const std::vector<uint8_t> w_no = {0xC8, 0x76, 0x01, 0x2A, 0x04};
      check(u3.written() == (omit ? w_no : w_ack), omit ? "omit=1: burst write drops the 0x01, payload intact"
                                                        : "omit=0: burst write keeps the 0x01, payload intact");
      u3.clear_written();
      u3.feed({0x00});
      pump(a3);
    }
  }

  // --- (9) a datapoint that never answers does not trip the fallback --------
  // Issue #35 (GWG_VBEM 0x2053 SW=0x1E): 54 consecutive `kmbus_eeprom`
  // entities went unanswered, and the first two of them switched bursting off
  // for the session although the unit bursts fine. A burst-sent read that times
  // out is now retried on a fresh ENQ; silent there as well, the datapoint is
  // what does not answer, and the burst counter is left alone.
  {
    FakeOptolink u9;
    Engine a9(&u9);
    int fallbacks = 0;
    int timeouts = 0;
    gwg_calls::wire(
        a9, [](const uint8_t *, uint8_t, uint16_t) {},
        [&](optolink::OptolinkResult r, uint16_t) {
          if (r == optolink::OptolinkResult::TIMEOUT)
            timeouts++;
        });
    a9.on_burst_fallback([&](uint8_t) { fallbacks++; });
    a9.begin();

    for (uint8_t i = 0; i < 5; ++i)
      burst_and_enq_silent(a9, u9, static_cast<uint8_t>(0x50 + i), 0x6E);
    check(timeouts == 5, "5 silent datapoints -> one TIMEOUT each, after the retry");
    check(fallbacks == 0, "  and no burst fallback: the ENQ-paced retries were silent too");

    sync_and_complete(a9, u9, 0x6F, 0x26);
    gwg_calls::read(a9, 0x0070, 1);
    pump(a9);
    const std::vector<uint8_t> burst70 = {0xCB, 0x70, 0x01, 0x04};
    check(u9.written() == burst70, "  bursting still on after them");
    u9.feed({0x5F});
    pump(a9);
  }

  // --- (10) bytes after the deadline are reported, not lost -----------------
  // The timeout branch drains the receive buffer, and INIT discards whatever
  // is not an ENQ -- so before this report a late answer left no trace, and a
  // TIMEOUT could not tell "too late" from "never".
  {
    FakeOptolink u10;
    Engine a10(&u10);
    std::vector<optolink::GwgLateAnswer> reports;
    int timeouts = 0;
    gwg_calls::wire(
        a10, [](const uint8_t *, uint8_t, uint16_t) {},
        [&](optolink::OptolinkResult r, uint16_t) {
          if (r == optolink::OptolinkResult::TIMEOUT)
            timeouts++;
        });
    a10.on_late_answer([&](const optolink::GwgLateAnswer &l) { reports.push_back(l); });
    a10.begin();

    // Late: the byte comes 600 ms after the request.
    gwg_calls::read(a10, 0x006E, 1);
    u10.feed({0x05});
    a10.loop();
    u10.clear_written();
    optolink::optolink_test_clock_advance(300);
    pump(a10);
    check(timeouts == 0, "a read unanswered on its ENQ: no TIMEOUT, it is retried");
    optolink::optolink_test_clock_advance(300);
    u10.feed({0x3C});
    pump(a10);
    check(reports.empty(), "  the report stays open while more may come");
    optolink::optolink_test_clock_advance(optolink::GWG_LATE_WATCH_MS);
    pump(a10);
    const bool one = reports.size() == 1;
    check(one, "  and is delivered once the watch lapses");
    if (one) {
      const auto &r = reports[0];
      check(r.address == 0x6E && r.received == 0 && r.expected == 1, "  address, nothing before the deadline, 1 due");
      check(r.late_count == 1 && r.late_stored == 1 && r.late[0] == 0x3C, "  the late byte itself");
      check(r.first_late_ms == 600, "  600 ms after the request: the deadline it needed");
      check(r.deadline_ms == 250 && r.retried && !r.burst, "  against the 250 ms default, sent on an ENQ, retried");
    }
    u10.feed({0x05});
    a10.loop();
    u10.feed({0x3D});
    pump(a10);
    check(timeouts == 0, "  the retry on the next ENQ is answered");
    optolink::optolink_test_clock_advance(optolink::GWG_BURST_WINDOW_MS + 100);  // no burst
    pump(a10);

    // Silent: reported once, as retried, then a TIMEOUT.
    gwg_calls::read(a10, 0x006F, 1);
    u10.feed({0x05});
    a10.loop();
    optolink::optolink_test_clock_advance(300);
    pump(a10);
    u10.feed({0x05});
    a10.loop();
    optolink::optolink_test_clock_advance(300);
    pump(a10);
    optolink::optolink_test_clock_advance(optolink::GWG_LATE_WATCH_MS + 1);
    pump(a10);
    check(timeouts == 1 && reports.size() == 2 && reports[1].retried && reports[1].late_count == 0,
          "a silent datapoint: reported once, as retried, then TIMEOUT");

    // Short: one of two bytes before the deadline, on the read and its retry.
    gwg_calls::read(a10, 0x0088, 2);
    for (int i = 0; i < 2; ++i) {
      u10.feed({0x05});
      a10.loop();
      u10.feed({0x01});
      pump(a10);
      optolink::optolink_test_clock_advance(300);
      pump(a10);
    }
    optolink::optolink_test_clock_advance(optolink::GWG_LATE_WATCH_MS + 1);
    pump(a10);
    check(timeouts == 2 && reports.size() == 4 && reports[2].received == 1 && reports[2].expected == 2 &&
              reports[2].late_count == 0 && reports[2].retried && reports[3].received == 1 && !reports[3].retried,
          "a short answer: 1 of 2 bytes reported, for the read and its retry");

    // The retry's ENQ closes the report: whatever follows it is the retry's.
    gwg_calls::read(a10, 0x006E, 1);
    u10.feed({0x05});
    a10.loop();
    u10.clear_written();
    optolink::optolink_test_clock_advance(300);
    pump(a10);
    optolink::optolink_test_clock_advance(200);
    u10.feed({0x3C, 0x05});
    pump(a10);
    check(reports.size() == 5 && reports[4].late_count == 1 && reports[4].first_late_ms == 500,
          "the retry's ENQ closes the report (late byte before it kept)");
    const std::vector<uint8_t> retry6e = {0x01, 0xCB, 0x6E, 0x01, 0x04};
    check(u10.written() == retry6e, "  and the retry goes out on it");
    u10.feed({0x26});
    pump(a10);
  }

  // --- (11) the response deadline is a runtime variable ---------------------
  // The answer deadline (LinkWindow::ANSWER_DEADLINE) is settable to find out how long a datapoint
  // needs (issue #35); the request watchdog has to grow with it, or the ENQ
  // wait it also covers would be cut short.
  {
    FakeOptolink u11;
    Engine a11(&u11);
    int responses = 0;
    int errors = 0;
    uint8_t value = 0;
    gwg_calls::wire(
        a11,
        [&](const uint8_t *d, uint8_t, uint16_t) {
          responses++;
          value = d[0];
        },
        [&](optolink::OptolinkResult, uint16_t) { errors++; });
    a11.begin();

    check(a11.window(optolink::LinkWindow::ANSWER_DEADLINE) == optolink::GWG_ANSWER_TIMEOUT_MS,
          "a new engine starts at 250 ms");
    gwg_calls::set_deadline(a11, 1000);
    gwg_calls::read(a11, 0x006E, 1);
    u11.feed({0x05});
    a11.loop();
    optolink::optolink_test_clock_advance(600);
    pump(a11);
    check(errors == 0, "1000 ms deadline: no TIMEOUT 600 ms in");
    u11.feed({0x3C});
    pump(a11);
    check(responses == 1 && value == 0x3C, "  the 600 ms answer is delivered");

    optolink::optolink_test_clock_advance(optolink::GWG_BURST_WINDOW_MS + 100);  // no burst
    pump(a11);  // read() stamps the request with the engine's last loop() time
    gwg_calls::read(a11, 0x006F, 1);
    pump(a11);
    optolink::optolink_test_clock_advance(optolink::GWG_WATCHDOG_MS + 200);
    pump(a11);
    check(errors == 0, "  the request watchdog grew by the same 750 ms");
    u11.feed({0x05});
    a11.loop();
    u11.feed({0x26});
    pump(a11);
    check(responses == 2 && errors == 0, "  and the late ENQ still carries the read");

    FakeOptolink u12;
    Engine a12(&u12);
    check(a12.window(optolink::LinkWindow::ANSWER_DEADLINE) == optolink::GWG_ANSWER_TIMEOUT_MS,
          "  another engine keeps its own deadline (250 ms)");
  }

  // --- (12) the window ends before the device stops listening --------------
  // Issue #35, 40 h log: bursts under 80 ms after the answer were answered,
  // from 100 ms mostly not.
  {
    FakeOptolink u13;
    Engine a13(&u13);
    gwg_calls::wire(a13, [](const uint8_t *, uint8_t, uint16_t) {}, [](optolink::OptolinkResult, uint16_t) {});
    a13.begin();

    sync_and_complete(a13, u13, 0x6F, 0x26);
    static_assert(60u < optolink::GWG_BURST_WINDOW_MS, "60 ms must be inside the burst window");
    static_assert(120u > optolink::GWG_BURST_WINDOW_MS, "120 ms must be past the burst window");
    optolink::optolink_test_clock_advance(60);
    pump(a13);
    gwg_calls::read(a13, 0x0070, 1);
    pump(a13);
    const std::vector<uint8_t> burst70 = {0xCB, 0x70, 0x01, 0x04};
    check(u13.written() == burst70, "60 ms after the answer: burst-sent");
    u13.clear_written();
    u13.feed({0x5F});
    pump(a13);

    optolink::optolink_test_clock_advance(120);
    pump(a13);
    gwg_calls::read(a13, 0x0071, 1);
    pump(a13);
    check(u13.written().empty(), "120 ms after the answer: waits for the ENQ");
    u13.feed({0x05});
    a13.loop();
    const std::vector<uint8_t> enq71 = {0x01, 0xCB, 0x71, 0x01, 0x04};
    check(u13.written() == enq71, "  and goes out on it");
    u13.feed({0x2C});
    pump(a13);
  }

  // --- (13) a silent burst-sent read is reported when it is retried ----------
  // Without a report the retry left no trace: the TIMEOUT comes only if the
  // retry goes unanswered too.
  {
    FakeOptolink u14;
    Engine a14(&u14);
    std::vector<optolink::GwgLateAnswer> reports;
    int timeouts = 0;
    gwg_calls::wire(
        a14, [](const uint8_t *, uint8_t, uint16_t) {},
        [&](optolink::OptolinkResult r, uint16_t) {
          if (r == optolink::OptolinkResult::TIMEOUT)
            timeouts++;
        });
    a14.on_late_answer([&](const optolink::GwgLateAnswer &l) { reports.push_back(l); });
    a14.begin();

    sync_and_complete(a14, u14, 0x6F, 0x26);
    optolink::optolink_test_clock_advance(40);
    pump(a14);
    gwg_calls::read(a14, 0x0070, 1);
    pump(a14);
    check(!u14.written().empty(), "burst-sent 40 ms after the answer");
    optolink::optolink_test_clock_advance(400);
    pump(a14);
    u14.feed({0x05});
    a14.loop();
    const bool one = reports.size() == 1;
    check(one, "  unanswered: reported once, by the retry's ENQ");
    if (one) {
      const auto &r = reports[0];
      check(r.address == 0x70 && r.retried && r.received == 0 && r.late_count == 0,
            "  address, retried, nothing received");
      check(r.enq_age_ms == 40, "  with the age of the sync it rode");
    }
    u14.feed({0x2C});
    pump(a14);
    check(timeouts == 0 && reports.size() == 1, "  the retry is answered: no TIMEOUT, no second report");
  }

  // --- (14) a read sent on an ENQ and answered on its retry is no burst ----
  // failure: the burst was not involved (#35, ESP32-S2).
  {
    FakeOptolink u15;
    Engine a15(&u15);
    int responses = 0;
    int fallbacks = 0;
    gwg_calls::wire(
        a15, [&](const uint8_t *, uint8_t, uint16_t) { responses++; }, [](optolink::OptolinkResult, uint16_t) {});
    a15.on_burst_fallback([&](uint8_t) { fallbacks++; });
    a15.begin();
    for (uint8_t addr : {0x70, 0x71, 0x72}) {
      optolink::optolink_test_clock_advance(optolink::GWG_BURST_WINDOW_MS + 100);  // no burst
      pump(a15);
      gwg_calls::read(a15, addr, 1);
      u15.feed({0x05});
      a15.loop();
      optolink::optolink_test_clock_advance(400);
      pump(a15);
      u15.feed({0x05});
      a15.loop();
      u15.feed({0x2C});
      pump(a15);
    }
    check(responses == 3 && fallbacks == 0, "(14) three reads answered on their retry: no fallback");
    u15.clear_written();
    gwg_calls::read(a15, 0x0073, 1);
    pump(a15);
    const std::vector<uint8_t> burst73 = {0xCB, 0x73, 0x01, 0x04};
    check(u15.written() == burst73, "(14)   the next read is still burst-sent");
    u15.feed({0x2D});
    pump(a15);
  }

  std::printf("gwg burst: %d failure(s)\n", failures);
  return failures == 0 ? 0 : 1;
}
