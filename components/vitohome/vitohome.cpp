#include "vitohome.h"

#include <algorithm>
#include <cinttypes>
#include <cstdio>
#include <cstring>
#include <limits>
#include <new>

#include "decode.h"
#include "esphome/core/application.h"
#include "esphome/core/hal.h"
#include "esphome/core/log.h"
#include "poll_schedule.h"
#ifdef VITOHOME_TIME_SYNC
#include "esphome/components/time/real_time_clock.h"
#endif
#if defined(VITOHOME_RECORDER) && defined(USE_API)
#include "esphome/components/api/api_server.h"
#endif
#ifdef VITOHOME_RECORDER_PERSIST
#include <esp_attr.h>
#include <esp_system.h>
#endif

namespace esphome::vitohome {

#ifdef VITOHOME_RECORDER_PERSIST
// RTC memory: kept across every reset but a power loss.
static RTC_NOINIT_ATTR RecorderHeader recorder_header;
static RTC_NOINIT_ATTR RecorderEntry recorder_entries[VITOHOME_RECORDER_PERSIST];
static const RecorderStore RECORDER_STORE{&recorder_header, recorder_entries, VITOHOME_RECORDER_PERSIST};

// The reset, if it kept RTC memory; nullptr if it did not (power on,
// brownout) or is not known.
static const char *kept_reset_reason() {
  switch (esp_reset_reason()) {
    case ESP_RST_SW:
      return "software";
    case ESP_RST_PANIC:
      return "panic";
    case ESP_RST_INT_WDT:
      return "interrupt watchdog";
    case ESP_RST_TASK_WDT:
      return "task watchdog";
    case ESP_RST_WDT:
      return "watchdog";
    case ESP_RST_DEEPSLEEP:
      return "deep sleep";
    default:
      return nullptr;
  }
}
#endif

static const char *const TAG = "vitohome";

void VitoHomeComponent::reserve_entities(std::size_t capacity) { this->entities_.init(capacity); }

void VitoHomeComponent::register_entity(VitoEntityBase *entity) {
  if (entity == nullptr)
    return;

  if (this->lanes_sized_) {
    ESP_LOGE(TAG, "register_entity() after the lanes were sized; entity ignored");
    return;
  }

  for (auto *registered : this->entities_) {
    if (registered == entity)
      return;
  }

  // Full only when codegen's upper bound is wrong. FixedVector would drop the
  // push_back silently and the entity would never poll.
  if (this->entities_.full()) {
    ESP_LOGE(TAG, "entity registry full (capacity %zu); '%s' dropped -- codegen entity count is wrong",
             this->entities_.capacity(), LOG_STR_ARG(entity->get_datapoint().name()));
    this->mark_failed(LOG_STR("entity registry full"));
    return;
  }

  entity->set_vitohome_parent(this);
  this->entities_.push_back(entity);
}

void VitoHomeComponent::setup() {
  // 8E2 near 4800 baud is enforced at config time (FINAL_VALIDATE_SCHEMA in
  // __init__.py), not read back from the bus: see the usb_uart note there.

#ifdef VITOHOME_TIME_SYNC
  // The clock has no platform, so the hub registers it, before the lanes are
  // sized: it takes a read slot, and a write slot when it corrects drift. The
  // platform entities are registered already; the generated setup() body runs
  // before App.setup() reaches this component.
  this->register_entity(&this->clock_);
#endif

  // One allocation per lane, never grown: the read and write lanes hold one
  // slot per registered entity, the raw lane raw_queue_size. A failed
  // allocation fails the component at boot. From here on register_entity()
  // refuses new entities, which the lanes would have no slot for.
  const std::size_t entity_count = this->entities_.size();
  this->lanes_sized_ = true;

  if (!this->read_queue_.reserve(entity_count)) {
    ESP_LOGE(TAG, "failed to allocate read queue for %zu entities", entity_count);
    this->mark_failed(LOG_STR("read queue allocation failed"));
    return;
  }

  if (!this->write_queue_.reserve(entity_count)) {
    ESP_LOGE(TAG, "failed to allocate write queue for %zu entities", entity_count);
    this->mark_failed(LOG_STR("write queue allocation failed"));
    return;
  }

  if (!this->raw_queue_.reserve(this->raw_queue_capacity_)) {
    ESP_LOGE(TAG, "failed to allocate raw queue with capacity %zu", this->raw_queue_capacity_);
    this->mark_failed(LOG_STR("raw queue allocation failed"));
    return;
  }

  this->apply_gwg_switches_();

  this->vito_.on_result([this](const optolink::Result &result) { this->on_result_(result); });

#ifdef VITOHOME_PROTOCOL_GWG
  // A warning: from here on polling gets one datapoint per ENQ interval (749 to
  // 2070 ms on the captures) until reboot, and the engine's own warning is
  // compiled out of normal builds.
  this->vito_.on_burst_fallback([this](uint8_t consecutive_failures) {
    this->gwg_burst_disabled_ = true;
    ESP_LOGW(TAG,
             "GWG burst disabled after %u unanswered burst-sent request(s); polling is now one "
             "telegram per ENQ for the rest of this session (burst frames %s the leading 0x01; "
             "see set_gwg_burst_omits_enq_ack()).",
             static_cast<unsigned>(consecutive_failures), this->gwg_burst_omits_enq_ack_ ? "omit" : "carry");
  });

  // A warning: a TIMEOUT alone does not say whether the device answered late,
  // short or not at all, and the deadline it needs is what
  // set_link_window(ANSWER_DEADLINE) sets.
  this->vito_.on_late_answer([](const optolink::GwgLateAnswer &late) {
    // The report can come after the next request went out: its own TYPE
    // byte names the mode.
    const char *mode = late.type == 0 ? "frame" : optolink::gwgTypeModeName(late.type);
    if (*mode == 0)
      mode = "raw";
    // A silent read, retried on the next ENQ: a TIMEOUT follows only if the
    // retry goes unanswered too.
    if (late.retried && late.received == 0 && late.late_count == 0) {
      if (late.burst) {
        ESP_LOGD(TAG, "GWG %s 0x%04X unanswered: enq age <=%" PRIu32 " ms (burst); retrying on the next ENQ", mode,
                 late.address, late.enq_age_ms);
      } else {
        ESP_LOGD(TAG,
                 "GWG %s 0x%04X unanswered: enq age <=%" PRIu32 " ms, enq->send %" PRIu32
                 " ms; retrying on the next ENQ",
                 mode, late.address, late.enq_age_ms, late.enq_to_send_ms);
      }
      return;
    }
    char hex[3 * sizeof(late.late) + 1] = "";
    for (uint8_t i = 0; i < late.late_stored; ++i)
      snprintf(hex + 3 * i, sizeof(hex) - 3 * i, " %02X", late.late[i]);
    if (late.late_count == 0) {
      ESP_LOGW(TAG, "GWG %s 0x%04X: %u of %u byte(s) within the %" PRIu32 " ms deadline, nothing after it%s", mode,
               late.address, late.received, late.expected, late.deadline_ms,
               late.retried ? " (retrying on the next ENQ)" : "");
      return;
    }
    ESP_LOGW(TAG,
             "GWG %s 0x%04X: %u of %u byte(s) within the %" PRIu32 " ms deadline; %u late byte(s), the first %" PRIu32
             " ms after the request:%s%s%s",
             mode, late.address, late.received, late.expected, late.deadline_ms, late.late_count, late.first_late_ms,
             hex, late.late_count > late.late_stored ? " ..." : "", late.retried ? " (retrying on the next ENQ)" : "");
  });
#endif

#ifdef VITOHOME_RECORDER
  // Before begin(), so the bytes it drains are recorded, with the link's
  // states and facts. Not fatal: the hub runs without it.
  this->recorder_restore_();
  const RecorderStore *store = nullptr;
#ifdef VITOHOME_RECORDER_PERSIST
  store = &RECORDER_STORE;
#endif
  const VitoRecorder::Clock clock = []() -> uint32_t { return micros(); };
  if (this->recorder_.allocate(this->recorder_size_, this->recorder_after_, this->recorder_freeze_on_, clock, store)) {
    this->iface_.set_recorder(&this->recorder_);
    this->recorder_.set_state_names(&SelectedEngine<ESPHomeUARTInterface>::state_name);
  } else {
    ESP_LOGW(TAG, "recorder: %u entries could not be allocated; recording off",
             static_cast<unsigned>(this->recorder_size_));
  }
#endif

  this->vito_.set_sink(optolink::LinkSink{&VitoHomeComponent::link_trace_, this});
  this->stats_.reset(millis());

  if (!this->vito_.begin()) {
    ESP_LOGE(TAG, "optolink engine begin() failed");
    this->mark_failed(LOG_STR("optolink engine begin() failed"));
    return;
  }

  // A timing point or window someone set is never silent: in every log
  // uploaded.
  for (uint8_t i = 0; i < optolink::TIMING_POINTS; ++i)
    this->warn_link_timing_(static_cast<TimingPoint>(i));
  for (uint8_t i = 0; i < optolink::LINK_WINDOWS; ++i)
    this->warn_link_window_(static_cast<LinkWindow>(i));

  // Start-up window for the first answer: max(PROTOCOL_VERIFY_MIN_MS, 3 * hub
  // interval), saturated at INT32_MAX for loop()'s signed-difference deadline
  // check.
  const uint32_t hub_interval = this->get_update_interval();
  constexpr uint32_t MAX_SIGNED_DEADLINE_MS = static_cast<uint32_t>(std::numeric_limits<int32_t>::max());

  uint32_t verify_window;
  if (hub_interval > MAX_SIGNED_DEADLINE_MS / 3u) {
    verify_window = MAX_SIGNED_DEADLINE_MS;
  } else {
    verify_window = hub_interval * 3u;
  }

  if (verify_window < PROTOCOL_VERIFY_MIN_MS)
    verify_window = PROTOCOL_VERIFY_MIN_MS;

  this->protocol_verify_pending_ = true;

  this->protocol_verify_deadline_ms_ = millis() + verify_window;

  // Entities are scheduled on hub ticks: a shorter interval runs at the hub's.
  for (auto *entity : this->entities_) {
    if (entity == nullptr)
      continue;

    if (entity->poll_interval() != 0 && entity->poll_interval() < hub_interval) {
      ESP_LOGW(TAG,
               "%s '%s': update_interval %" PRIu32 " ms is shorter than the hub's %" PRIu32
               " ms; effective rate is the hub interval",
               entity->entity_kind(), LOG_STR_ARG(entity->get_datapoint().name()), entity->poll_interval(),
               hub_interval);
    }
  }

  if (this->identify_device_)
    this->ident_start_();

  ESP_LOGI(TAG, "ready, %zu entities registered", this->entities_.size());
}

void VitoHomeComponent::loop() {
  if (this->is_failed())
    return;
#ifdef VITOHOME_RECORDER
  this->recorder_.set_pass(++this->loop_pass_);
#endif

#ifdef VITOHOME_RAW_SCRIPT
  // A timed raw frame owns the port; the engine is parked meanwhile.
  if (this->raw_script_.active()) {
    this->raw_script_loop_();
  } else {
    this->vito_.loop();
  }
#else
  this->vito_.loop();
#endif

  // Hold the main loop awake only while the engine holds a write back
  // (default: never). start()/stop() are no-ops when already in state.
  if (this->vito_.wants_fast_loop()) {
    this->fast_loop_.start();
  } else {
    this->fast_loop_.stop();
  }

  // Closes an RX frame log line once the bus is quiet (VITOHOME_LOG_FRAMES,
  // vito_uart_interface.h); nothing otherwise.
  this->iface_.frame_tick();
#ifdef VITOHOME_RECORDER
  this->recorder_loop_();
#endif

  if (this->protocol_verify_pending_) {
    if (this->link_established_) {
      this->protocol_verify_pending_ = false;
      ESP_LOGI(TAG, "%s link established", PROTOCOL_NAME);
    } else if (static_cast<int32_t>(App.get_loop_component_start_time() - this->protocol_verify_deadline_ms_) >= 0) {
      this->protocol_verify_pending_ = false;

      // Not fatal: a wrong `protocol:` looks the same from here as a boiler
      // that is off or in service at boot. Polling goes on; the first answer
      // clears the error (link_note_alive_()) and repeats a failed
      // identification.
      ESP_LOGE(TAG,
               "%s link not established; check wiring and that the device speaks this protocol. "
               "Still trying.",
               PROTOCOL_NAME);

      this->publish_link_(false);
      this->status_set_error(LOG_STR("no Optolink link established"));
    }
  }

  // Watchdog for a lost engine callback; the engines time out sooner.
  if (this->in_flight_op_ != OpType::NONE) {
    const uint32_t now = App.get_loop_component_start_time();

    if (now - this->in_flight_started_ms_ > this->in_flight_watchdog_ms_) {
      // A lost engine callback is a link-health signal too.
      this->link_note_error_();

      VitoEntityBase *entity = nullptr;
      const OpType operation = this->take_in_flight_(entity);

      switch (operation) {
        case OpType::IDENT:
          ESP_LOGW(TAG, "Identification read exceeded watchdog (%" PRIu32 " ms)", this->in_flight_watchdog_ms_);
          this->ident_handle_error_();
          break;

        case OpType::RAW:
          ESP_LOGW(TAG, "Raw %s 0x%04X exceeded watchdog (%" PRIu32 " ms)", this->raw_is_write_ ? "write" : "read",
                   this->raw_dp_.address(), this->in_flight_watchdog_ms_);
          this->raw_handle_error_(optolink::OptolinkResult::TIMEOUT);
          break;

        case OpType::READ:
        case OpType::WRITE:
        case OpType::RMW_READ:
          // set_in_flight_() is the only writer of the pair, so an entity
          // operation always carries its entity.
          if (entity == nullptr)
            break;
          ESP_LOGW(TAG, "In-flight %s to %s exceeded watchdog (%" PRIu32 " ms). Clearing.",
                   operation == OpType::WRITE      ? "write"
                   : operation == OpType::RMW_READ ? "read-before-write"
                                                   : "read",
                   LOG_STR_ARG(entity->get_datapoint().name()), this->in_flight_watchdog_ms_);
          if (operation == OpType::READ) {
            if (this->rmw_verify_entity_ == entity)
              this->rmw_verify_entity_ = nullptr;  // the read-back is lost; never verify a later poll
            entity->read_queued_ = false;
            entity->handle_error(optolink::OptolinkResult::TIMEOUT);
          } else if (operation == OpType::WRITE) {
            if (this->rmw_verify_entity_ == entity)
              this->rmw_verify_entity_ = nullptr;
            entity->write_in_flight_ = false;
            entity->handle_write_error(optolink::OptolinkResult::TIMEOUT);
          } else {
            this->rmw_abort_(entity, optolink::OptolinkResult::TIMEOUT, "read-before-write lost (watchdog)");
          }
          break;

        case OpType::NONE:
          break;
      }
    }
  }

  // Dispatch the next queued request if the bus is idle.
  this->dispatch_next_();
}

void VitoHomeComponent::apply_gwg_switches_() {
#ifdef VITOHOME_PROTOCOL_GWG
  this->vito_.set_write_eot_before_payload(this->gwg_write_eot_before_payload_);
  this->vito_.set_burst_omits_enq_ack(this->gwg_burst_omits_enq_ack_);
#endif
}

#ifdef VITOHOME_PROTOCOL_GWG
const char *VitoHomeComponent::gwg_mode_in_flight_() const {
  AddressSpace space = AddressSpace::OWN;
  if (this->in_flight_op_ == OpType::RAW) {
    if (this->raw_frame_)
      return "frame";
    if (this->raw_layer_ != RawLayer::NONE) {
      const char *name = optolink::gwgTypeModeName(this->raw_code_);
      return *name != '\0' ? name : "raw";
    }
    space = this->raw_space_;
  } else if (this->in_flight_ != nullptr) {
    space = this->in_flight_->space();
  }
  const char *name = space_name(space);
  return *name != '\0' ? name : "physical";
}
#endif

void VitoHomeComponent::arm_watchdog_(uint8_t telegrams) {
  this->in_flight_started_ms_ = App.get_loop_component_start_time();
  this->in_flight_watchdog_ms_ = in_flight_watchdog_ms(IN_FLIGHT_WATCHDOG_MS, telegrams);
}

bool VitoHomeComponent::set_link_timing(TimingPoint point, uint32_t ms) {
  const uint32_t asked = ms;
  if (!this->vito_.set_timing(point, ms)) {
    ESP_LOGW(TAG, "set_link_timing: the %s link has no %s", PROTOCOL_NAME, optolink::timing_name(point));
    return false;
  }
  if (ms != asked) {
    ESP_LOGW(TAG, "set_link_timing: %" PRIu32 " ms is past the bound, %" PRIu32 " ms set", asked, ms);
  }
  // Before setup() the logger is not up yet; setup() warns then.
  if (this->is_ready())
    this->warn_link_timing_(point);
  return true;
}

#ifdef VITOHOME_RECORDER
static const char *const TAG_RECORDER = "vitohome.recorder";
// Lines per loop pass: the dump must not starve the link or flood the log's
// consumers.
static constexpr uint8_t RECORDER_LINES_PER_PASS = 2;

void VitoHomeComponent::recorder_restore_() {
#ifdef VITOHOME_RECORDER_PERSIST
  const char *reason = kept_reset_reason();
  if (reason == nullptr || !this->previous_.restore(RECORDER_STORE, []() -> uint32_t { return micros(); }))
    return;
  this->previous_reset_ = reason;
  this->previous_.set_state_names(&SelectedEngine<ESPHomeUARTInterface>::state_name);
  ESP_LOGI(TAG_RECORDER, "%u entries kept from before the restart (%s); dumped once a log client connects",
           static_cast<unsigned>(this->previous_.held()), reason);
#endif
}

bool VitoHomeComponent::recorder_audience_() const {
#ifdef USE_API
  return api::global_api_server != nullptr && api::global_api_server->is_connected();
#else
  return true;
#endif
}

void VitoHomeComponent::recorder_start_previous_dump_() {
  if (!this->previous_.start_dump())
    return;
  ESP_LOGI(TAG_RECORDER, "rec from before the restart (reset: %s)", this->previous_reset_);
  ESP_LOGI(TAG_RECORDER, "rec protocol %s, times in ms from the first entry", PROTOCOL_NAME);
}

void VitoHomeComponent::recorder_start_live_dump_() {
  if (!this->recorder_.start_dump())
    return;
  ESP_LOGI(TAG_RECORDER, "rec protocol %s, times in ms from the first entry", PROTOCOL_NAME);
  for (uint8_t i = 0; i < optolink::TIMING_POINTS; ++i)
    this->warn_link_timing_(static_cast<TimingPoint>(i));
  for (uint8_t i = 0; i < optolink::LINK_WINDOWS; ++i)
    this->warn_link_window_(static_cast<LinkWindow>(i));
}

void VitoHomeComponent::recorder_dump() {
  if (this->recorder_.dumping() || this->previous_.dumping() || !this->recorder_.enabled()) {
    ESP_LOGW(TAG_RECORDER, "%s", this->recorder_.enabled() ? "a dump is running" : "recording is off");
    return;
  }
  if (this->previous_.enabled()) {
    this->previous_shown_ = true;
    this->live_after_previous_ = true;
    this->recorder_start_previous_dump_();
    return;
  }
  this->recorder_start_live_dump_();
}

void VitoHomeComponent::recorder_arm() {
  if (this->recorder_.dumping() || this->previous_.dumping())
    return;
  this->previous_.release();
  this->recorder_.arm();
}

void VitoHomeComponent::recorder_loop_() {
  // Held until someone can read them: the ring from before the restart once,
  // and with dump_on_freeze each failure's entries as soon as they are taken.
  const bool idle = !this->recorder_.dumping() && !this->previous_.dumping();
  if (idle && this->previous_.enabled() && !this->previous_shown_ && this->recorder_audience_()) {
    this->previous_shown_ = true;
    this->recorder_start_previous_dump_();
  } else if (idle && this->recorder_dump_on_freeze_ && this->recorder_.frozen_by_failure() &&
             this->recorder_audience_()) {
    this->recorder_start_live_dump_();
  }
  VitoRecorder &rec = this->previous_.dumping() ? this->previous_ : this->recorder_;
  if (!rec.dumping())
    return;
  char line[VitoRecorder::LINE_CAPACITY];
  for (uint8_t i = 0; i < RECORDER_LINES_PER_PASS; ++i) {
    if (!rec.next_dump_line(line, sizeof(line))) {
      ESP_LOGI(TAG_RECORDER, "rec end");
      if (&rec == &this->previous_ && this->live_after_previous_) {
        this->live_after_previous_ = false;
        this->recorder_start_live_dump_();
      }
      return;
    }
    ESP_LOGI(TAG_RECORDER, "%s", line);
  }
}
#else
void VitoHomeComponent::recorder_dump() { ESP_LOGW(TAG, "recorder_dump: no `recorder:` configured"); }
void VitoHomeComponent::recorder_arm() { ESP_LOGW(TAG, "recorder_arm: no `recorder:` configured"); }
#endif

void VitoHomeComponent::warn_link_timing_(TimingPoint point) const {
  const uint32_t ms = this->vito_.timing(point);
  const uint32_t standard = this->vito_.timing_default(point);
  if (ms == standard)
    return;
  ESP_LOGW(TAG, "diagnostic link timing active: %s %" PRIu32 " ms (default %" PRIu32 " ms)",
           optolink::timing_name(point), ms, standard);
}

bool VitoHomeComponent::set_link_window(LinkWindow window, uint32_t ms) {
  const uint32_t asked = ms;
  if (!this->vito_.set_window(window, ms)) {
    ESP_LOGW(TAG, "set_link_window: the %s link has no %s", PROTOCOL_NAME, optolink::window_name(window));
    return false;
  }
  if (ms != asked) {
    ESP_LOGW(TAG, "set_link_window: %" PRIu32 " ms is out of bounds, %" PRIu32 " ms set", asked, ms);
  }
  if (this->is_ready())
    this->warn_link_window_(window);
  return true;
}

void VitoHomeComponent::warn_link_window_(LinkWindow window) const {
  const uint32_t ms = this->vito_.window(window);
  const uint32_t standard = this->vito_.window_default(window);
  if (ms == standard)
    return;
  ESP_LOGW(TAG, "diagnostic link window active: %s %" PRIu32 " ms (default %" PRIu32 " ms)",
           optolink::window_name(window), ms, standard);
}

void VitoHomeComponent::set_gwg_write_eot_before_payload(bool eot_first) {
  this->gwg_write_eot_before_payload_ = eot_first;
  this->apply_gwg_switches_();
}

void VitoHomeComponent::set_gwg_burst_omits_enq_ack(bool omit) {
  this->gwg_burst_omits_enq_ack_ = omit;
  this->apply_gwg_switches_();
}

void VitoHomeComponent::dispatch_next_() {
  if (this->in_flight_op_ != OpType::NONE)
    return;
#ifdef VITOHOME_RAW_SCRIPT
  if (this->raw_script_.active())
    return;
#endif

  // A merged read-modify-write goes out before anything else: nothing may use
  // the bus between its read and its write (rmw_pending_, vitohome.h).
  if (this->rmw_pending_ != nullptr) {
    this->rmw_dispatch_write_();
    return;
  }

  // Identification goes before regular traffic, so the device shows in the
  // first seconds of the log.
  if (this->ident_running_()) {
    // On GWG the identification is in the virtual space: Vitosoft's tables put
    // `SystemIdent` 0xF8..0xFB under Virtual_READ, and vcontrold reads 0xF8
    // length 4 with GETVADDR (0xC7). The physical space holds other bytes
    // there. The operating unit's bytes are XRAM.
    AddressSpace ident_space = IS_GWG ? AddressSpace::GWG_VIRTUAL : AddressSpace::OWN;
    if (!this->probing_ && this->ident_.xram())
      ident_space = AddressSpace::GWG_XRAM;
    const IdentSequence::Read read = this->ident_read_();
    const bool ident_dispatched = this->send_read_(read.address, read.length, ident_space);
    if (ident_dispatched) {
      this->set_in_flight_(OpType::IDENT);

      ESP_LOGV(TAG, "Dispatched identification read 0x%04X len %u", read.address, read.length);
    } else if (!this->vito_.busy()) {
      // A permanent refusal (unreachable for these addresses) would spin here
      // with nothing in flight for the watchdog. Treat it as a failed step,
      // as the watchdog would.
      ESP_LOGE(TAG, "Engine refused identification read 0x%04X (permanent); skipping", read.address);
      this->ident_handle_error_();
    }

    return;
  }

  // The scan console goes before writes and polls: a person is waiting at a
  // button, and the lane is empty unless someone scans.
  if (!this->raw_queue_.empty()) {
    this->dispatch_raw_front_();
    return;
  }

  if (this->dispatch_write_front_())
    return;

  // Where reaching a space costs a protocol switch (space_has_switch_cost():
  // over P300 a GFA read detours to KW and back, up to two ENQ waits), the next
  // queued read in the same space goes first, so a run of them shares one
  // switch. With one slot per entity, the others wait at most one such run.
  if (space_has_switch_cost(this->last_space_)) {
    const AddressSpace space = this->last_space_;
    (void) this->read_queue_.move_first_to_front_if(
        [space](VitoEntityBase *e) { return e != nullptr && e->space() == space; });
  }
  this->dispatch_read_front_();
}

// The entity lanes hand over like dispatch_raw_front_(): peek at the head, give
// it to the engine, remove it once accepted; a busy engine leaves it at the
// head. No lock is held across the hand-off, so an entity's error handler,
// which may publish and run automations that queue a write, is called from
// here. The head cannot change in between: only the hub's loop removes from a
// lane or inserts at its head.

bool VitoHomeComponent::dispatch_write_front_() {
  VitoEntityBase *entity = nullptr;
  if (!this->write_queue_.try_front(entity))
    return false;

  if (entity == nullptr) {
    ESP_LOGE(TAG, "null entity in write queue; dropping item");
    this->write_queue_.drop_front();
    return true;
  }

  if (entity->needs_rmw()) {
    // Read first (RMW_READ) the whole write datapoint, in the entity's space:
    // exactly what the merged write replaces. Config validation rules out a
    // state_address here, so read and write are one register.
    const Datapoint &wdp = entity->get_write_datapoint();
    if (wdp.length() == 0 || wdp.length() > MAX_RMW_BLOCK) {
      // Unreachable with a validated config; no partial block goes out.
      ESP_LOGE(TAG, "%s: %u-byte read-modify-write exceeds %u bytes; dropping",
               LOG_STR_ARG(entity->get_datapoint().name()), wdp.length(), MAX_RMW_BLOCK);
      this->write_queue_.drop_front();
      entity->write_queued_ = false;
      entity->handle_write_error(optolink::OptolinkResult::LENGTH);
      return true;
    }
    if (!this->send_read_(wdp.address(), wdp.length(), entity->space())) {
      if (this->vito_.busy())
        return true;  // transient: stays at the head
      ESP_LOGE(TAG, "Engine refused read-before-write for %s (permanent); dropping",
               LOG_STR_ARG(entity->get_datapoint().name()));
      this->write_queue_.drop_front();
      entity->write_queued_ = false;
      entity->handle_write_error(optolink::OptolinkResult::ERROR);
      return true;
    }
    this->write_queue_.drop_front();
    this->set_in_flight_(OpType::RMW_READ, entity, read_telegram_count(entity->space(), wdp.length()));
    entity->write_queued_ = false;
    entity->write_in_flight_ = true;
    ESP_LOGV(TAG, "Dispatched read-before-write for %s (%u bytes, bit_mask 0x%02X)",
             LOG_STR_ARG(entity->get_datapoint().name()), wdp.length(), entity->field_mask());
    return true;
  }

  // A GWG entity writes in the mode it polls in, as Vitosoft pairs them
  // (EEPROM_READ/EEPROM_WRITE, BE_READ/BE_WRITE). An action (VitoActionButton)
  // sends the procedure call an `access: rpc` read sends, for its effect.
  const Datapoint &wdp = entity->get_write_datapoint();
  if (!this->send_write_(wdp.address(), entity->write_data(), entity->write_length(), entity->space(),
                         entity->rpc_prefix(), entity->rpc_prefix_len())) {
    // Busy is transient. Any other refusal is permanent (unreachable with a
    // validated config): the write is dropped, so the lane cannot spin, and
    // the entity is told, so one waiting for the answer (VitoClock) does not
    // wait forever.
    if (this->vito_.busy())
      return true;  // transient: stays at the head
    ESP_LOGE(TAG, "Engine refused write for %s (permanent); dropping", LOG_STR_ARG(entity->get_datapoint().name()));
    this->write_queue_.drop_front();
    entity->write_queued_ = false;
    entity->handle_write_error(optolink::OptolinkResult::ERROR);
    return true;
  }

  // write_queued_ clears now, so a newer value can queue while this waits for
  // its ACK.
  this->write_queue_.drop_front();
  this->set_in_flight_(OpType::WRITE, entity);
  this->last_space_ = entity->space();
  entity->write_queued_ = false;
  entity->write_in_flight_ = true;

  ESP_LOGV(TAG, "Dispatched write for %s (%u bytes)", LOG_STR_ARG(entity->get_datapoint().name()),
           entity->write_length());
  return true;
}

void VitoHomeComponent::dispatch_read_front_() {
  VitoEntityBase *entity = nullptr;
  if (!this->read_queue_.try_front(entity))
    return;

  if (entity == nullptr) {
    ESP_LOGE(TAG, "null entity in read queue; dropping item");
    this->read_queue_.drop_front();
    return;
  }

  const Datapoint &datapoint = entity->get_datapoint();

  // The entity's space picks the telegram (send_read_): a GWG access mode, an
  // `access: rpc` call with its prefix, an `access: gfa` read.
  if (!this->send_read_(datapoint.address(), datapoint.length(), entity->space(), entity->rpc_prefix(),
                        entity->rpc_prefix_len())) {
    // As in the write lane; a dropped read is scheduled again when next due.
    if (this->vito_.busy())
      return;  // transient: stays at the head
    ESP_LOGE(TAG, "Engine refused read for %s (permanent); dropping", LOG_STR_ARG(entity->get_datapoint().name()));
    this->read_queue_.drop_front();
    entity->read_queued_ = false;
    return;
  }

  this->read_queue_.drop_front();
  this->set_in_flight_(OpType::READ, entity, read_telegram_count(entity->space(), datapoint.length()));
  this->last_space_ = entity->space();

  ESP_LOGV(TAG, "Dispatched read for %s", LOG_STR_ARG(entity->get_datapoint().name()));
}

bool VitoHomeComponent::request_priority_read(VitoEntityBase *entity) {
  if (entity == nullptr)
    return false;

  if (entity->read_queued_) {
    // Already queued: move that read to the head instead of adding a second
    // one. Otherwise a read-back waits behind the rest of the poll cycle. Not
    // in the lane means its read is in flight; nothing to move.
    static_cast<void>(this->read_queue_.move_to_front(entity));
    return true;
  }

  // Flag first, roll back if the lane refuses, so the entity is never marked
  // queued while absent from the lane.
  entity->read_queued_ = true;

  if (!this->read_queue_.push_front(entity)) {
    entity->read_queued_ = false;
    return false;
  }

  return true;
}

void VitoHomeComponent::schedule_due_entities_() {
  const uint32_t now = App.get_loop_component_start_time();

  // The next due time steps from the previous one, not from `now`
  // (poll_schedule_step()): `now` is a few ms past the tick that called
  // update(), so an interval equal to the hub's, or a multiple, would land just
  // past a tick, fire or not by jitter, and creep. Anything due within half a
  // tick counts as due: the next chance is a whole tick away.
  const uint32_t slack = this->get_update_interval() / 2;

  std::size_t queued = 0;
  std::size_t skipped = 0;
  std::size_t rejected = 0;

  for (auto *entity : this->entities_) {
    if (entity == nullptr)
      continue;

    // VitoClock reads on its own sync schedule, at the head of the lane.
    if (!entity->wants_polling())
      continue;

    const PollDecision decision = poll_schedule_step(
        now, entity->next_due_ms_, poll_backoff_interval(entity->poll_interval(), entity->timeout_streak_), slack);

    if (!decision.due)
      continue;

    // Due but not read yet since its last queueing: the backlog this counts.
    // Its schedule stays put, so it is due again on the next cycle.
    if (entity->read_queued_) {
      ++skipped;
      continue;
    }

    // Flag first, roll back if the lane refuses (as in request_priority_read()).
    entity->read_queued_ = true;

    if (!this->read_queue_.push_back(entity)) {
      entity->read_queued_ = false;
      ++rejected;
      continue;
    }

    // Only a queued read advances the schedule; a refused one is retried next
    // tick.
    if (entity->poll_interval() != 0)
      entity->next_due_ms_ = decision.next_due_ms;

    ++queued;
  }

  if (skipped != 0) {
    ESP_LOGW(TAG, "Poll cycle: %zu due entities still queued from an earlier cycle", skipped);
  }

  if (rejected != 0) {
    ESP_LOGE(TAG, "Poll cycle: read queue rejected %zu due entities (size=%zu, capacity=%zu)", rejected,
             this->read_queue_.size(), this->read_queue_.capacity());
  }

  ESP_LOGV(TAG, "Queued %zu reads", queued);
}

void VitoHomeComponent::update() {
  if (this->is_failed())
    return;

#ifdef VITOHOME_TIME_SYNC
  // The sync schedule runs at the hub's update_interval granularity.
  this->clock_.tick(App.get_loop_component_start_time());
#endif

  if (this->entities_.empty())
    return;

  this->schedule_due_entities_();
}

void VitoHomeComponent::dump_config() {
  // Consecutive lines go out as one ESP_LOGCONFIG, as in ESPHome core: each
  // call site costs flash. The raw lane is the largest fixed allocation, so
  // its capacity is shown.
  ESP_LOGCONFIG(TAG,
                "VitoHome:\n"
                "  Source revision: %s\n"
                "  Protocol: %s\n"
                "  Entities: %zu\n"
                "  Raw queue capacity: %zu",
                this->source_revision_, PROTOCOL_NAME, this->entities_.size(), this->raw_queue_capacity_);
#ifdef VITOHOME_RECORDER
  ESP_LOGCONFIG(TAG, "  Recorder: %u entries, %u after a failure, freezes on %s%s%s%s%s",
                static_cast<unsigned>(this->recorder_.size()), static_cast<unsigned>(this->recorder_after_),
                (this->recorder_freeze_on_ & RECORDER_FREEZE_TIMEOUT) != 0 ? "timeout " : "",
                (this->recorder_freeze_on_ & RECORDER_FREEZE_ERROR) != 0 ? "error " : "",
                (this->recorder_freeze_on_ & RECORDER_FREEZE_RETRY) != 0 ? "retry " : "",
                this->recorder_freeze_on_ == 0 ? "the dump only" : "",
                this->recorder_dump_on_freeze_ ? ", dumped when frozen" : "");
#endif
#if defined(VITOHOME_PROTOCOL_KW)
  ESP_LOGCONFIG(TAG, "  Link timing: ENQ to send %" PRIu32 " ms, answer to next %" PRIu32 " ms",
                this->vito_.timing(TimingPoint::ENQ_TO_SEND), this->vito_.timing(TimingPoint::ANSWER_TO_NEXT));
#elif !defined(VITOHOME_PROTOCOL_GWG)
  ESP_LOGCONFIG(TAG,
                "  Link timing: ENQ to SYNC %" PRIu32 " ms, frame to ACK %" PRIu32 " ms, ACK to next %" PRIu32
                " ms, ENQ to send (KW detour) %" PRIu32 " ms",
                this->vito_.timing(TimingPoint::ENQ_TO_SYNC), this->vito_.timing(TimingPoint::FRAME_TO_ACK),
                this->vito_.timing(TimingPoint::ANSWER_TO_NEXT), this->vito_.timing(TimingPoint::ENQ_TO_SEND));
#else
  ESP_LOGCONFIG(
      TAG, "  Link timing: ENQ to send %" PRIu32 " ms, 01 to telegram %" PRIu32 " ms, answer deadline %" PRIu32 " ms",
      this->vito_.timing(TimingPoint::ENQ_TO_SEND), this->vito_.timing(TimingPoint::ACK_TO_TELEGRAM),
      this->vito_.window(LinkWindow::ANSWER_DEADLINE));
#endif

  // At INFO, not CONFIG: a log client that connects after the boot gets the
  // identification and the finder link at the default level INFO too.
  if (this->ident_done_()) {
    ESP_LOGI(TAG, "Device identification: %s", ident_text(this->ident_.ident()).c_str());
    if (this->setup_probe_.list() == nullptr || this->setup_probe_.done())
      this->ident_log_link_();
  }
  if (!this->setup_probe_lists_.empty()) {
    ESP_LOGCONFIG(TAG, "  Setup probe: %u list(s)", static_cast<unsigned>(this->setup_probe_lists_.size()));
  }

#ifdef USE_TEXT_SENSOR
  if (this->raw_result_sensor_count_ > 0) {
    ESP_LOGCONFIG(TAG, "  Scan console: %u scan_result sensor(s) attached", this->raw_result_sensor_count_);
  }
#endif

  if (ESPHomeUARTInterface::frame_logging_enabled()) {
    ESP_LOGCONFIG(TAG, "  Frame logging: ON (tag 'vitohome.frames')");
  }

  // queue_raw_op()'s gates (raw_access / unsafe_raw_writes).
#ifdef VITOHOME_RAW_UNRESTRICTED
  ESP_LOGCONFIG(TAG, "  Raw access: unrestricted (queue_raw_op)");
#endif
#ifdef VITOHOME_RAW_UNSAFE_WRITES
  ESP_LOGCONFIG(TAG, "  Unsafe raw writes: ON");
#endif

  if (this->is_failed()) {
    ESP_LOGE(TAG, "  Setup FAILED");
  }

  // No loop over entities_: ESPHome core calls each component's dump_config().
  // The clock is no component, so it is called here. The climate channels are
  // not components either, but have nothing to print.
#ifdef VITOHOME_TIME_SYNC
  this->clock_.dump_config();
#endif
}

bool VitoHomeComponent::request_write(VitoEntityBase *entity) {
  // A procedure call carries its parameter, not a write payload, and may carry
  // none at all (VitoActionButton).
  if (entity == nullptr || (entity->write_length() == 0 && !entity->is_rpc()))
    return false;

  if (entity->write_queued_) {
    // Still queued: the staged payload is already the newest, and the queued
    // write sends it.
    return true;
  }

  // Idle, or a write is in flight with its bytes already in the engine's
  // packet: the staged payload is newer and needs a write of its own. Flag
  // first, roll back if the lane refuses.
  entity->write_queued_ = true;

  if (!this->write_queue_.push_back(entity)) {
    entity->write_queued_ = false;

    ESP_LOGE(TAG, "write queue full (%zu/%zu); write for %s was not queued", this->write_queue_.size(),
             this->write_queue_.capacity(), LOG_STR_ARG(entity->get_datapoint().name()));

    return false;
  }

  return true;
}

// ---------------------------------------------------------------------------
// Requests
// ---------------------------------------------------------------------------
// Each lane's operation becomes one Request for the engine (read_request() and
// write_request() in address_space.h for a space). A request the protocol has
// no telegram for is refused like one the engine refuses (false while idle),
// which the callers treat as permanent. Config validation keeps such spaces
// out of the YAML.

bool VitoHomeComponent::send_read_(uint16_t address, uint8_t length, AddressSpace space, const uint8_t *parameter,
                                   uint8_t parameter_len) {
  optolink::Request request;
  return read_request(space, address, length, parameter, parameter_len, request) && this->vito_.submit(request);
}

bool VitoHomeComponent::send_write_(uint16_t address, const uint8_t *data, uint8_t length, AddressSpace space,
                                    const uint8_t *parameter, uint8_t parameter_len) {
  optolink::Request request;
  return write_request(space, address, data, length, parameter, parameter_len, request) && this->vito_.submit(request);
}

// The engine refuses a lane its protocol lacks; over P300 a KW telegram takes
// the detour.
bool VitoHomeComponent::send_raw_op_(uint16_t address, uint8_t length, RawLayer layer, uint8_t code,
                                     const uint8_t *payload, uint8_t payload_len) {
  (void) payload_len;  // == length when a payload is given (enqueue_raw_)
  optolink::Lane lane;
  switch (layer) {
    case RawLayer::P300:
      lane = optolink::Lane::P300;
      break;
    case RawLayer::KW:
      lane = optolink::Lane::KW;
      break;
    case RawLayer::GWG:
      lane = optolink::Lane::GWG;
      break;
    default:
      return false;
  }
  return this->vito_.submit(optolink::make_request(lane, code, address, length, payload));
}

bool VitoHomeComponent::send_raw_frame_(const uint8_t *bytes, uint8_t len, uint8_t answer_length) {
  return this->vito_.submit(optolink::make_frame(bytes, len, answer_length));
}

// ---------------------------------------------------------------------------
// Engine callbacks: response / error routing
// ---------------------------------------------------------------------------
// Every completed transaction goes to its owner: identification, the raw
// console, or the entity in flight (VitoClock included).

// `result.address` is the one in the device's answer on P300, the request's
// on KW and GWG. The hub knows what is in flight (in_flight_op_, in_flight_);
// the address only cross-checks it.
void VitoHomeComponent::link_trace_(void *context, optolink::LinkTrace trace, uint8_t value, uint16_t arg) {
  auto *self = static_cast<VitoHomeComponent *>(context);
  if (trace == optolink::LinkTrace::FACT)
    self->stats_.fact(value);
#ifdef VITOHOME_RECORDER
  if (self->recorder_.enabled())
    VitoRecorder::link_trace(&self->recorder_, trace, value, arg);
#else
  (void) arg;
#endif
}

static const char *const TAG_STATS = "vitohome.stats";

void VitoHomeComponent::log_stats(const char *label) {
  char line[400];
  this->stats_.format(line, sizeof(line), millis());
  ESP_LOGI(TAG_STATS, "stats v1 %s %s %s", PROTOCOL_TAG, label != nullptr && label[0] != '\0' ? label : "-", line);
}

void VitoHomeComponent::reset_stats() { this->stats_.reset(millis()); }

void VitoHomeComponent::on_result_(const optolink::Result &result) {
  // From the dispatch of the request in flight.
  this->stats_.result(result.status, App.get_loop_component_start_time() - this->in_flight_started_ms_);
#ifdef VITOHOME_RECORDER
  this->recorder_.result(result.status, result.address);
#endif
  // A telegram sent again, each worth a line: a KW one the device met with
  // silence, on its next ENQ (on a VScotHO1_72 about 4 in 1000 on KW, 9 in
  // 1000 for the first telegram of a P300 detour), or the first P300 one
  // after a SYNC, NACKed (about 1 in 7000 SYNCs).
  if (result.retry_after_nack) {
    ESP_LOGI(TAG, "0x%04X: NACKed after the SYNC, sent again: %s", result.address,
             result.status == optolink::OptolinkResult::OK ? "answered" : optolink::errorToString(result.status));
  } else if (result.retries != 0) {
    ESP_LOGI(TAG, "0x%04X: no answer, sent again on the next ENQ: %s", result.address,
             result.status == optolink::OptolinkResult::OK ? "answered" : optolink::errorToString(result.status));
  }
  if (result.status == optolink::OptolinkResult::OK) {
#ifdef VITOHOME_PROTOCOL_GWG
    // The timing of every answered read, at DEBUG.
    const optolink::Timing &timing = result.timing;
    if (timing.answer_timed && timing.enq_paced && this->vito_.timing(TimingPoint::ACK_TO_TELEGRAM) > 0) {
      ESP_LOGD(TAG,
               "GWG timing: %s 0x%04X enq age <=%" PRIu32 " ms, enq->send %" PRIu32 " ms, 01->rest %" PRIu32
               " ms, send->response %" PRIu32 " ms",
               this->gwg_mode_in_flight_(), result.address, timing.enq_age_ms, timing.enq_to_send_ms, timing.ack_gap_ms,
               timing.send_to_answer_ms);
    } else if (timing.answer_timed && timing.enq_paced) {
      ESP_LOGD(TAG,
               "GWG timing: %s 0x%04X enq age <=%" PRIu32 " ms, enq->send %" PRIu32 " ms, send->response %" PRIu32
               " ms",
               this->gwg_mode_in_flight_(), result.address, timing.enq_age_ms, timing.enq_to_send_ms,
               timing.send_to_answer_ms);
    } else if (timing.answer_timed) {
      ESP_LOGD(TAG, "GWG timing: %s 0x%04X enq age <=%" PRIu32 " ms (burst), send->response %" PRIu32 " ms",
               this->gwg_mode_in_flight_(), result.address, timing.enq_age_ms, timing.send_to_answer_ms);
    }
#endif
    this->link_note_alive_();
#ifdef VITOHOME_PROTOCOL_GWG
    this->gwg_note_all_ff_(result.data, result.length);
#endif
    ++this->answers_total_;
    this->on_response_(ResponseView{result.data, result.length, result.address, result.unserved_eeprom},
                       result.address);
    return;
  }

  // Link health counts silence, not failed operations. NACK and DEVICE_ERROR
  // (a complete, checksum-valid error frame) are answers: they reset the
  // streak and satisfy start-up verification. TIMEOUT advances it. ERROR,
  // CRC and LENGTH are corrupt traffic, possibly line noise, and prove
  // neither.
  switch (result.status) {
    case optolink::OptolinkResult::NACK:
    case optolink::OptolinkResult::DEVICE_ERROR:
      this->link_note_alive_();
      break;

    case optolink::OptolinkResult::TIMEOUT:
#ifdef VITOHOME_PROTOCOL_GWG
      // GWG has no error telegram: an address the unit does not serve in the
      // requested mode goes unanswered too. Only a request that never went
      // out for want of an ENQ says anything about the link (never_sent);
      // otherwise a run of silent datapoints would publish a unit that keeps
      // sending ENQs offline.
      if (result.never_sent) {
        this->link_note_error_();
      } else if (result.timing.enq_paced) {
        // The same two numbers as an answered telegram's `GWG timing:` line,
        // to tell a stale ENQ from a too-early answer to it.
        const uint32_t enq_to_send = this->vito_.timing(TimingPoint::ENQ_TO_SEND);
        const uint32_t ack_to_telegram = this->vito_.timing(TimingPoint::ACK_TO_TELEGRAM);
        if (ack_to_telegram > 0) {
          ESP_LOGD(TAG,
                   "GWG %s 0x%04X unanswered: enq age <=%" PRIu32 " ms, enq->send %" PRIu32 " ms, 01->rest %" PRIu32
                   " ms (ENQ_TO_SEND %" PRIu32 " ms, ACK_TO_TELEGRAM %" PRIu32 " ms)",
                   this->gwg_mode_in_flight_(), result.address, result.timing.enq_age_ms, result.timing.enq_to_send_ms,
                   result.timing.ack_gap_ms, enq_to_send, ack_to_telegram);
        } else {
          ESP_LOGD(TAG,
                   "GWG %s 0x%04X unanswered: enq age <=%" PRIu32 " ms, enq->send %" PRIu32 " ms (ENQ_TO_SEND %" PRIu32
                   " ms)",
                   this->gwg_mode_in_flight_(), result.address, result.timing.enq_age_ms, result.timing.enq_to_send_ms,
                   enq_to_send);
        }
      }
#else
      // Most open frames are candidates the controller does not answer; the
      // ordinary reads around them carry the link's state.
      if (this->in_flight_op_ != OpType::RAW || !this->raw_frame_)
        this->link_note_error_();
#endif
      break;

    case optolink::OptolinkResult::ERROR:
    case optolink::OptolinkResult::CRC:
    case optolink::OptolinkResult::LENGTH:
    default:
      break;
  }

  this->on_error_(result);
}

void VitoHomeComponent::on_response_(const ResponseView &response, uint16_t request_address) {
  VitoEntityBase *entity = nullptr;
  const OpType operation = this->take_in_flight_(entity);

  if (operation == OpType::IDENT) {
    this->ident_handle_response_(response);
    return;
  }

  if (operation == OpType::RAW) {
    // A live check on P300 only; KW and GWG echo the request address.
    if (response.address != this->raw_dp_.address()) {
      ESP_LOGW(TAG, "Raw response address 0x%04X does not match in-flight 0x%04X; dropping", response.address,
               this->raw_dp_.address());
      this->raw_handle_error_(optolink::OptolinkResult::ERROR);
      return;
    }

    this->raw_handle_response_(response);
    return;
  }

  if (entity == nullptr) {
    ESP_LOGW(TAG, "Response received for 0x%04X but no in-flight request", request_address);
    return;
  }

  // A write and an RMW_READ go to the write address, a read to the state
  // address. A live check on P300 only.
  const uint16_t expected_address = (operation == OpType::WRITE || operation == OpType::RMW_READ)
                                        ? entity->get_write_datapoint().address()
                                        : entity->get_datapoint().address();

  if (expected_address != response.address) {
    ESP_LOGW(TAG, "Response address 0x%04X does not match in-flight 0x%04X; dropping", response.address,
             expected_address);

    // A failed operation, as in on_error_(): clear its state only (a newer
    // queued write keeps write_queued_) and tell the entity. VitoClock needs
    // the call to leave its phase, or it never syncs again; for the others a
    // dropped read counts like a timeout. The frame was valid, so the link
    // stays alive.
    if (operation == OpType::READ) {
      if (this->rmw_verify_entity_ == entity)
        this->rmw_verify_entity_ = nullptr;
      entity->read_queued_ = false;
      entity->handle_error(optolink::OptolinkResult::ERROR);
    } else if (operation == OpType::WRITE) {
      if (this->rmw_verify_entity_ == entity)
        this->rmw_verify_entity_ = nullptr;
      entity->write_in_flight_ = false;
      entity->handle_write_error(optolink::OptolinkResult::ERROR);
    } else if (operation == OpType::RMW_READ) {
      // Never merge and write back bytes of another address.
      this->rmw_abort_(entity, optolink::OptolinkResult::ERROR, "read-before-write answered for another address");
    }

    return;
  }

  if (operation == OpType::RMW_READ) {
    this->rmw_handle_read_(entity, response);
    return;
  }

  if (operation == OpType::WRITE) {
    entity->write_in_flight_ = false;

    // The acknowledgement byte of KW and GWG (see raw_handle_response_); P300
    // has none.
    if (response.data != nullptr && response.data_length >= 1) {
      ESP_LOGD(TAG, "Write to %s acknowledged (answered 0x%02X)", LOG_STR_ARG(entity->get_datapoint().name()),
               response.data[0]);
    } else {
      ESP_LOGD(TAG, "Write to %s acknowledged", LOG_STR_ARG(entity->get_datapoint().name()));
    }

    // A newer value was queued meanwhile: this ACK is for the older one, while
    // the entity's staged state is the newer. Publishing or reading back now
    // would show a value the device does not have yet; the newer write's ACK
    // does both.
    if (entity->write_queued_) {
      ESP_LOGV(TAG, "Write ACK for %s superseded by a newer queued value", LOG_STR_ARG(entity->get_datapoint().name()));
      if (this->rmw_verify_entity_ == entity)
        this->rmw_verify_entity_ = nullptr;  // the newer write re-reads first
      return;
    }

    entity->handle_write_response(response);
    if (this->rmw_verify_entity_ == entity && !entity->wants_read_back())
      this->rmw_verify_entity_ = nullptr;  // no read-back is coming

    // Siblings first, then the writer's read-back at the head, in front of
    // them: it is the one the verification waits for.
    this->refresh_siblings_(entity);

    if (entity->wants_read_back()) {
      if (!this->request_priority_read(entity)) {
        ESP_LOGE(TAG, "read queue full (%zu/%zu); immediate read-back for %s was not queued", this->read_queue_.size(),
                 this->read_queue_.capacity(), LOG_STR_ARG(entity->get_datapoint().name()));
      }
    }

    return;
  }

  if (operation == OpType::READ) {
    entity->read_queued_ = false;
    this->note_poll_answer_(entity);
    if (this->rmw_verify_entity_ == entity)
      this->rmw_verify_read_back_(entity, response);
    entity->handle_response(response);
    this->share_read_response_(entity, response);
    return;
  }

  ESP_LOGW(TAG, "Response received for %s with no valid operation type", LOG_STR_ARG(entity->get_datapoint().name()));
}

// ---------------------------------------------------------------------------
// Read coalescing (see share_read_response_ in vitohome.h)
// ---------------------------------------------------------------------------

VitoEntityBase *VitoHomeComponent::take_waiting_on_same_read_(VitoEntityBase *reader, std::size_t &from) {
  const std::size_t count = this->entities_.size();
  while (from < count) {
    VitoEntityBase *e = this->entities_[from++];
    // read_queued_ means in the lane or in flight, and `reader` is the one in
    // flight. VitoClock reads for its own state machine and is left out.
    if (e == nullptr || e == reader || !e->read_queued_ || !e->wants_polling() || !e->reads_same_datapoint(*reader))
      continue;
    if (!this->read_queue_.remove(e))
      continue;  // flagged but not in the lane: nothing to take
    e->read_queued_ = false;
    return e;
  }
  return nullptr;
}

void VitoHomeComponent::share_read_response_(VitoEntityBase *reader, const ResponseView &response) {
  // One entity at a time, each fully out of the lane before its handler runs:
  // a handler publishes, and an automation on that state may queue a write or
  // a read of its own.
  unsigned shared = 0;
  std::size_t from = 0;
  while (VitoEntityBase *e = this->take_waiting_on_same_read_(reader, from)) {
    this->note_poll_answer_(e);
    // Any read that completes after the merged write shows the state after it,
    // so it serves as that write's read-back.
    if (this->rmw_verify_entity_ == e)
      this->rmw_verify_read_back_(e, response);
    e->handle_response(response);
    ++shared;
  }
  if (shared > 0) {
    ESP_LOGV(TAG, "%s: answer shared with %u more entit%s reading 0x%04X", LOG_STR_ARG(reader->get_datapoint().name()),
             shared, shared == 1 ? "y" : "ies", reader->get_datapoint().address());
  }
}

void VitoHomeComponent::share_read_error_(VitoEntityBase *reader, optolink::OptolinkResult error) {
  unsigned shared = 0;
  std::size_t from = 0;
  while (VitoEntityBase *e = this->take_waiting_on_same_read_(reader, from)) {
    if (this->rmw_verify_entity_ == e)
      this->rmw_verify_entity_ = nullptr;  // as for the reader: never verify a later poll against it
    if (error == optolink::OptolinkResult::TIMEOUT)
      this->note_poll_timeout_(e);
    e->handle_error(error);
    ++shared;
  }
  if (shared > 0) {
    ESP_LOGD(TAG, "%s: %s also reported to %u more entit%s reading 0x%04X", LOG_STR_ARG(reader->get_datapoint().name()),
             optolink::errorToString(error), shared, shared == 1 ? "y" : "ies", reader->get_datapoint().address());
  }
}

bool VitoHomeComponent::refresh_all() {
  // millis(), not the loop start time: called from a button or lambda, maybe
  // in another component's loop slot.
  const uint32_t now = millis();

  if (this->last_refresh_all_ms_ != 0 && now - this->last_refresh_all_ms_ < REFRESH_ALL_MIN_INTERVAL_MS) {
    ESP_LOGW(TAG, "refresh_all() suppressed (last one %" PRIu32 " ms ago, min interval %" PRIu32 " ms)",
             now - this->last_refresh_all_ms_, REFRESH_ALL_MIN_INTERVAL_MS);
    return false;
  }

  this->last_refresh_all_ms_ = now;

  // Polled entities only, by the scheduler's own test; VitoClock keeps its
  // own schedule (next_sync_ms_).
  unsigned refreshed = 0;
  for (auto *entity : this->entities_) {
    if (entity == nullptr || !entity->wants_polling())
      continue;
    entity->next_due_ms_ = 0;
    ++refreshed;
  }

  ESP_LOGI(TAG, "refresh_all(): %u entities marked due; queue drains at normal pace", refreshed);

  return true;
}

void VitoHomeComponent::publish_link_(bool up) {
  const int8_t next = up ? 1 : 0;

  if (this->link_state_ == next)
    return;

  this->link_state_ = next;

  ESP_LOGI(TAG, "Optolink link %s", up ? "online" : "offline");

#ifdef USE_BINARY_SENSOR
  for (uint16_t i = 0; i < this->link_sensor_count_; i++) {
    if (this->link_sensors_[i] != nullptr)
      this->link_sensors_[i]->publish_state(up);
  }
#endif
}

void VitoHomeComponent::link_note_alive_() {
  const bool was_online = this->link_state_ == 1;
  this->link_established_ = true;
  this->link_error_streak_ = 0;
  this->publish_link_(true);
  // Raised when the start-up window passed without a link (loop()).
  this->status_clear_error();
  // On link-up, repeat an identification that ended unknown while the device
  // was silent. Only on this edge, so a device without the identification
  // addresses is asked once per link-up. Safe inside the engine callback: it
  // only moves the state machine, and what is in flight is not identification
  // (it was DONE).
  if (!was_online && this->identify_device_ && this->ident_done_() && !this->ident_.ident().known()) {
    ESP_LOGI(TAG, "Link is up; repeating the device identification that failed earlier");
    this->ident_start_();
  }
  // The component status mirrors the link too (status LED, HA diagnostics):
  // the connectivity binary_sensor is optional.
  this->status_clear_warning();
}

#ifdef VITOHOME_PROTOCOL_GWG
void VitoHomeComponent::gwg_note_all_ff_(const uint8_t *data, uint8_t length) {
  // GWG has no error telegram: an address the unit does not serve in the
  // requested mode may be answered with 0xFF, which completes the transaction
  // and keeps the link "established". A GWG_VBEM (SW 0x7A) answered 0xFF to all
  // 13 BE-mode addresses its own Vitosoft catalog names.
  //
  // Counts whole responses of 0xFF only, resets on any other, warns once until
  // reboot. Datapoints that really read 0xFF (an unset enum, a missing sensor)
  // trip it only when they are all the config has.
  if (length == 0)
    return;

  for (uint8_t i = 0; i < length; i++) {
    if (data[i] != 0xFF) {
      this->gwg_all_ff_streak_ = 0;
      return;
    }
  }

  if (this->gwg_all_ff_warned_)
    return;

  if (this->gwg_all_ff_streak_ < GWG_ALL_FF_WARN_AFTER)
    ++this->gwg_all_ff_streak_;

  if (this->gwg_all_ff_streak_ == GWG_ALL_FF_WARN_AFTER) {
    this->gwg_all_ff_warned_ = true;
    ESP_LOGW(TAG,
             "GWG: the last %u responses were 0xFF in every byte. The link is up, but the unit is "
             "most likely not serving these addresses in the requested access mode -- GWG answers "
             "an unserved address with 0xFF rather than an error. Check the `access:` mode before "
             "trusting any of these values, and do not write to them.",
             static_cast<unsigned>(GWG_ALL_FF_WARN_AFTER));
  }
}
#endif

void VitoHomeComponent::link_note_error_() {
  if (this->link_error_streak_ < LINK_OFFLINE_AFTER_ERRORS)
    ++this->link_error_streak_;

  if (this->link_error_streak_ == LINK_OFFLINE_AFTER_ERRORS) {
    this->publish_link_(false);
    // Cleared by link_note_alive_().
    this->status_set_warning("optolink link offline");
  }
}

void VitoHomeComponent::note_poll_timeout_(VitoEntityBase *entity) {
  // A dead link times every entity out, which is no reason to poll any of them
  // less. After the first timeout the streak advances only if the link answered
  // something since this entity's previous one.
  if (entity->timeout_streak_ != 0 && entity->answers_at_timeout_ == this->answers_total_)
    return;
  entity->answers_at_timeout_ = this->answers_total_;
  if (entity->timeout_streak_ < 0xFF)
    ++entity->timeout_streak_;
  const uint32_t interval = entity->poll_interval();
  if (entity->timeout_streak_ == POLL_BACKOFF_AFTER && interval != 0 && interval != POLL_NEVER) {
    ESP_LOGW(TAG,
             "%s: %u timeouts in a row while other datapoints answer; polling it less often (every %" PRIu32
             " s, up to %" PRIu32 "x) until it answers",
             LOG_STR_ARG(entity->get_datapoint().name()), static_cast<unsigned>(POLL_BACKOFF_AFTER),
             poll_backoff_interval(interval, entity->timeout_streak_) / 1000u, POLL_BACKOFF_MAX_FACTOR);
  }
}

void VitoHomeComponent::note_poll_answer_(VitoEntityBase *entity) {
  if (entity->timeout_streak_ >= POLL_BACKOFF_AFTER) {
    ESP_LOGI(TAG, "%s answers again; polling every %" PRIu32 " s", LOG_STR_ARG(entity->get_datapoint().name()),
             entity->poll_interval() / 1000u);
  }
  entity->timeout_streak_ = 0;
}

void VitoHomeComponent::on_error_(const optolink::Result &result) {
  const optolink::OptolinkResult error = result.status;
  const uint16_t request_address = result.address;
  VitoEntityBase *entity = nullptr;
  const OpType operation = this->take_in_flight_(entity);

  if (operation == OpType::IDENT) {
    ESP_LOGD(TAG, "%s read 0x%04X failed (%s)", this->probing_ ? "Setup probe" : "Identification", request_address,
             optolink::errorToString(error));

    this->ident_error_ = error;
    this->ident_handle_error_();
    return;
  }

  if (operation == OpType::RAW) {
    this->raw_handle_error_(error, result.error_code, result.error_code_length);
    return;
  }

  const char *name = entity != nullptr ? LOG_STR_ARG(entity->get_datapoint().name()) : "?";

  switch (error) {
    case optolink::OptolinkResult::TIMEOUT:
      // While the link is offline every request times out and the hub keeps
      // asking. "Optolink link offline" said so once; one ERROR per datapoint
      // would fill the log for as long as the device stays away.
      if (this->link_state_ == 0) {
        ESP_LOGV(TAG, "[TIMEOUT] %s (0x%04X) - link offline", name, request_address);
      } else {
        ESP_LOGE(TAG, "[TIMEOUT] %s (0x%04X) - Optolink not responding", name, request_address);
      }
      break;

    case optolink::OptolinkResult::LENGTH:
      ESP_LOGE(TAG, "[LENGTH]  %s (0x%04X) - invalid payload length", name, request_address);
      break;

    case optolink::OptolinkResult::NACK:
      ESP_LOGW(TAG,
               "[NACK]    %s (0x%04X) — heater rejected request "
               "(unsupported address?)",
               name, request_address);
      break;

    case optolink::OptolinkResult::CRC:
      ESP_LOGE(TAG, "[CRC]     %s (0x%04X) - checksum mismatch", name, request_address);
      break;

    case optolink::OptolinkResult::DEVICE_ERROR:
      ESP_LOGW(TAG, "[DEVERR]  %s (0x%04X) - device returned an error frame", name, request_address);
      break;

    case optolink::OptolinkResult::ERROR:
    default:
      ESP_LOGE(TAG, "[ERROR]   %s (0x%04X) - protocol error", name, request_address);
      break;
  }

  if (entity == nullptr)
    return;

  if (operation == OpType::READ) {
    if (this->rmw_verify_entity_ == entity)
      this->rmw_verify_entity_ = nullptr;  // the read-back failed; never verify a later poll against it
    entity->read_queued_ = false;
    if (error == optolink::OptolinkResult::TIMEOUT)
      this->note_poll_timeout_(entity);
    entity->handle_error(error);
    this->share_read_error_(entity, error);
  } else if (operation == OpType::WRITE) {
    if (this->rmw_verify_entity_ == entity)
      this->rmw_verify_entity_ = nullptr;
    entity->write_in_flight_ = false;

    // The device value is unchanged; the entity keeps its state. A newer
    // queued write stays queued.
    entity->handle_write_error(error);
  } else if (operation == OpType::RMW_READ) {
    // Without the current bytes there is nothing to merge into: no blind
    // write.
    this->rmw_abort_(entity, error, "read-before-write failed");
  } else {
    ESP_LOGW(TAG, "Error callback for %s had no valid operation type", name);
  }
}

}  // namespace esphome::vitohome
