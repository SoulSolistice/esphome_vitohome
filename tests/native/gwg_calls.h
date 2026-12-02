#pragma once

// The calls the GWG harnesses and proofs make: read(), write(), telegram()
// and frame(), each a Request to GwgExchange (optolink_gwg.h), its Result
// reported through callbacks; last() keeps the last Result.

#include <cstdint>

#include "optolink_gwg.h"
#include "trace_sink.h"

namespace gwg_calls {

namespace live = esphome::vitohome::optolink;

template<class P> using Exchange = live::GwgExchange<P>;

// The last Result delivered through wire(), its data pointer cleared.
inline live::Result &last() {
  static live::Result result{};
  return result;
}

// The timing report comes before its answer.
template<class P, class R, class F, class T> void wire(Exchange<P> &e, R on_response, F on_error, T on_timing) {
  e.set_sink(trace_sink::counting());
  e.on_result([on_response, on_error, on_timing](const live::Result &r) {
    last() = r;
    last().data = nullptr;
    if (r.status != live::OptolinkResult::OK) {
      on_error(r.status, r.address);
      return;
    }
    if (r.timing.answer_timed)
      on_timing(r.timing.enq_age_ms, r.timing.send_to_answer_ms, r.address);
    on_response(r.data, r.length, r.address);
  });
}
template<class P, class R, class F> void wire(Exchange<P> &e, R on_response, F on_error) {
  wire(e, on_response, on_error, [](uint32_t, uint32_t, uint16_t) {});
}

template<class P, class B, class L> void wire_diagnostics(Exchange<P> &e, B on_fallback, L on_late) {
  e.on_burst_fallback(on_fallback);
  e.on_late_answer(on_late);
}

template<class P> void set_timing(Exchange<P> &e, live::TimingPoint point, uint32_t ms) { e.set_timing(point, ms); }
template<class P> void set_deadline(Exchange<P> &e, uint32_t ms) {
  e.set_window(live::LinkWindow::ANSWER_DEADLINE, ms);
}

template<class P>
void configure(Exchange<P> &e, bool burst_omits_ack, bool eot_first, uint32_t delay_ms, uint32_t deadline_ms) {
  e.set_burst_omits_enq_ack(burst_omits_ack);
  e.set_write_eot_before_payload(eot_first);
  set_timing(e, live::TimingPoint::ENQ_TO_SEND, delay_ms);
  set_deadline(e, deadline_ms);
}

template<class P> bool busy(const Exchange<P> &e) { return e.busy(); }
template<class P> bool holding(const Exchange<P> &e) { return e.wants_fast_loop(); }

template<class P>
bool read(Exchange<P> &e, uint16_t address, uint8_t length, live::GWGAccessMode mode = live::GWGAccessMode::PHYSICAL) {
  return e.submit(live::make_request(live::Lane::GWG, live::gwgReadTypeByte(mode), address, length, nullptr));
}

// A mode without a write TYPE byte, and an EEPROM write of other than one
// cell, are refused, as the hub refuses them. The two-byte EEPROM pair is
// telegram()'s.
template<class P>
bool write(Exchange<P> &e, uint16_t address, const uint8_t *data, uint8_t length,
           live::GWGAccessMode mode = live::GWGAccessMode::PHYSICAL) {
  if (data == nullptr || !live::gwgModeIsWritable(mode) || (mode == live::GWGAccessMode::EEPROM && length != 1))
    return false;
  return e.submit(live::make_request(live::Lane::GWG, live::gwgWriteTypeByte(mode), address, length, data));
}

template<class P>
bool telegram(Exchange<P> &e, uint8_t type, uint16_t address, uint8_t length, const uint8_t *data = nullptr) {
  return e.submit(live::make_request(live::Lane::GWG, type, address, length, data));
}

template<class P> bool frame(Exchange<P> &e, const uint8_t *bytes, uint8_t length, uint8_t answer_length) {
  return e.submit(live::make_frame(bytes, length, answer_length));
}

}  // namespace gwg_calls
