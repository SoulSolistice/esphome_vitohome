// Host proof for components/vitohome/ring_buffer.h.
//
// RingBuffer replaces the three std::deque queues the hub pushed/popped in its
// run loop (read_queue_, write_queue_, raw_queue_) with a task-synchronized
// ring whose capacity is fixed by a single reserve() at setup(). This pins the
// semantics the call sites rely on:
//   - reserve() is ONE-SHOT: it sizes the lane once (capacity 0 included) and
//     every later reserve() is rejected; before it, capacity is 0 and every
//     push is rejected while the buffer reports empty AND full,
//   - FIFO via push_back + try_front + try_pop_front (the poll/write/raw lanes
//     all consume front-to-back),
//   - push_front prepends ahead of the queue (the write-ack read-back path),
//     including into an empty ring and across the wrap boundary,
//   - full() rejects without corruption (the raw lane's over-capacity drop;
//     every rejected push leaves the buffer byte-identical),
//   - the clock-sync chain rides the entity lanes without ever being droppable:
//     push_front() puts the sync read ahead of pending polls, and a lane sized
//     to entities_.size() always has the clock's own slot (vito_clock.h),
//   - the hub's dispatch hand-off, try_front() + drop_front() (hand_off()
//     below), removes the front item exactly when the engine accepted it
//     (engine busy = RETAINED and retried; accepted = REMOVED), and holds no
//     lock while the engine is asked, so the hand-off may queue onto the same
//     ring,
//   - the head/tail wraparound arithmetic is correct across the modulo
//     boundary,
//   - a POD struct element (like RawOp) round-trips by trivial copy,
//   - move_to_front() moves an already-queued element to the head and keeps
//     the order of the rest, across the wrap boundary too; absent = no change
//     (the read-back of an entity whose poll is already queued).
//   - move_first_to_front_if() does the same for the first element a predicate
//     accepts (the hub's address-space affinity for GFA reads).
//
// Built under -fsanitize=address,undefined: any off-by-one in the wraparound,
// a push_front underflow, or a read of the unallocated backing would be an
// out-of-bounds access and trap here.
//
// -DVITOHOME_NATIVE_TEST selects the header's no-op host mutex stand-in, so
// this proof needs no ESPHome include tree; device builds always use the real
// esphome::Mutex. The proof is single-threaded by design -- it proves the
// queue semantics, not the locking; the lock itself is ESPHome's audited
// primitive.
//
// Build (see build_and_run.sh):
//   g++ -std=gnu++20 -Wall -Wextra -fsanitize=address,undefined
//       -DVITOHOME_NATIVE_TEST -I<component root> proof_ring_buffer.cpp

#include <cstdint>
#include <cstdio>

#include <csignal>
#include <sys/wait.h>
#include <unistd.h>

#include "ring_buffer.h"

using esphome::vitohome::RingBuffer;

static int g_fail = 0;
static void check(bool ok, const char *what) {
  std::printf("  %-58s %s\n", what, ok ? "ok" : "FAIL");
  if (!ok)
    ++g_fail;
}

// The hub's dispatch hand-off (vitohome.cpp, dispatch_raw_front_() and
// dispatch_*_front_()): look at the head, offer it to the engine, remove it
// only if the engine took it. `accept` stands for the engine and runs with NO
// queue lock held -- the point of the pattern, and the difference from the
// consume_front_if() it replaced.
enum class Handoff { EMPTY, RETAINED, REMOVED };
template<typename T, typename Accept> static Handoff hand_off(RingBuffer<T> &q, Accept &&accept) {
  T value{};
  if (!q.try_front(value))
    return Handoff::EMPTY;
  if (!accept(value))
    return Handoff::RETAINED;
  q.drop_front();
  return Handoff::REMOVED;
}

// A POD stand-in for RawOp: exercises trivial-copy of a struct element, not
// just a pointer/scalar.
struct Op {
  uint16_t address;
  uint8_t bytes[4];
  bool is_write;
};

static void test_unreserved() {
  std::printf("== before reserve(): capacity 0 rejects everything ==\n");
  RingBuffer<int> q;
  int out = -1;
  check(!q.initialized(), "unreserved buffer reports uninitialized");
  check(q.empty() && q.full() && q.size() == 0 && q.capacity() == 0, "unreserved buffer is empty, full, capacity 0");
  check(!q.push_back(1) && !q.push_front(2), "every push is rejected before reserve()");
  check(!q.try_front(out) && !q.try_pop_front(out) && out == -1, "try_front/try_pop_front reject and leave out alone");
  check(hand_off(q, [](int) { return true; }) == Handoff::EMPTY, "the hand-off reports EMPTY before reserve()");
}

static void test_reserve_one_shot() {
  std::printf("== reserve() is one-shot ==\n");
  {
    RingBuffer<int> q;
    check(q.reserve(0) && q.initialized() && q.capacity() == 0, "reserve(0) initializes an unused lane");
    check(!q.push_back(1), "reserve(0) still rejects pushes");
    check(!q.reserve(4), "a second reserve() after reserve(0) is rejected");
    check(q.capacity() == 0, "the rejected reserve() changed nothing");
  }
  {
    RingBuffer<int> q;
    check(q.reserve(4) && q.initialized() && q.capacity() == 4, "reserve(4) succeeds once");
    check(!q.reserve(8), "a second reserve() is rejected");
    check(q.capacity() == 4, "capacity is unchanged by the rejected reserve()");
    check(q.push_back(1), "the buffer stays usable after the rejected reserve()");
  }
}

static void test_fifo_and_full() {
  std::printf("== FIFO fill / try_front / try_pop_front / full ==\n");
  RingBuffer<int> q;
  check(q.reserve(4), "reserve(4) succeeds");
  check(q.empty() && !q.full() && q.size() == 0, "reserved buffer starts empty");
  check(q.capacity() == 4, "capacity() reports the reserved size");

  check(q.push_back(10) && q.push_back(20) && q.push_back(30), "three push_back succeed");
  check(q.size() == 3 && !q.full(), "size tracks pushes");
  check(q.push_back(40), "fourth push_back fills it");
  check(q.full() && q.size() == 4, "full() true at capacity");

  int out = -1;
  check(!q.push_back(50), "push_back on a full buffer returns false");
  check(q.size() == 4 && q.try_front(out) && out == 10, "rejected push leaves the buffer unchanged");

  check(q.try_front(out) && out == 10 && q.size() == 4, "try_front peeks without removing");
  check(q.try_pop_front(out) && out == 10, "try_pop_front returns the oldest element");
  check(q.try_front(out) && out == 20 && q.size() == 3, "pop advanced to the next-oldest");
  check(q.try_pop_front(out) && out == 20, "FIFO order holds");
  check(q.try_pop_front(out) && out == 30, "FIFO order holds");
  check(q.try_pop_front(out) && out == 40 && q.empty(), "buffer empty after draining every element");
  out = -1;
  check(!q.try_pop_front(out) && out == -1, "try_pop_front on empty rejects and leaves out alone");
}

static void test_push_front() {
  std::printf("== push_front (read-back ahead of the queue) ==\n");
  RingBuffer<int> q;
  check(q.reserve(4), "reserve(4) succeeds");

  // Into an EMPTY ring first: head wraps from 0 to capacity-1.
  check(q.push_front(7), "push_front into an empty ring succeeds");
  int out = -1;
  check(q.try_pop_front(out) && out == 7 && q.empty(), "the prepended element is the front");

  check(q.push_back(1) && q.push_back(2), "two push_back succeed");
  check(q.push_front(9), "push_front prepends ahead of 1, 2");
  check(q.try_front(out) && out == 9 && q.size() == 3, "push_front prepends at the head");
  check(q.try_pop_front(out) && out == 9, "prepended element pops first");
  check(q.try_front(out) && out == 1, "after the prepended element, FIFO order resumes");

  // Buffer holds [1, 2] (size 2) in a capacity-4 ring; two more pushes fill it.
  check(q.push_back(3) && q.push_back(4) && q.full(), "mix of front/back fills to capacity");
  check(!q.push_front(8), "push_front on a full buffer returns false");
  check(q.try_front(out) && out == 1 && q.size() == 4, "rejected push_front leaves the buffer unchanged");
}

static void test_hand_off() {
  std::printf("== try_front + drop_front (the dispatch hand-off) ==\n");
  RingBuffer<int> q;
  check(q.reserve(3), "reserve(3) succeeds");

  int seen = -1;
  check(hand_off(q,
                 [&](int v) {
                   seen = v;
                   return true;
                 }) == Handoff::EMPTY &&
            seen == -1,
        "EMPTY on an empty ring; consumer never invoked");

  check(q.push_back(11) && q.push_back(22), "two elements queued");

  // Engine busy: consumer declines, the item must stay at the front.
  int calls = 0;
  check(hand_off(q,
                 [&](int v) {
                   ++calls;
                   seen = v;
                   return false;
                 }) == Handoff::RETAINED,
        "RETAINED when the consumer declines");
  int out = -1;
  check(calls == 1 && seen == 11, "consumer saw the front exactly once");
  check(q.size() == 2 && q.try_front(out) && out == 11, "declined item stays at the front");

  // Engine accepted: the item is removed, order behind it intact.
  check(hand_off(q,
                 [&](int v) {
                   seen = v;
                   return true;
                 }) == Handoff::REMOVED,
        "REMOVED when the consumer accepts");
  check(seen == 11 && q.size() == 1, "the accepted item was the observed front");
  check(q.try_front(out) && out == 22, "the next element moved up");

  check(hand_off(q, [](int) { return true; }) == Handoff::REMOVED, "drains to empty");
  check(hand_off(q, [](int) { return true; }) == Handoff::EMPTY, "EMPTY once drained");
}

static void test_clock_chain_on_entity_lanes() {
  std::printf("== clock-sync chain on the read/write entity lanes ==\n");
  // Mirrors VitoClock's chain (components/vitohome/vito_clock.h) after it moved
  // off the raw scan-console lane and onto the ordinary entity lanes.
  //
  // The claim being pinned: GIVEN a lane reserved to the true entity count, the
  // chain cannot be dropped -- the read_queued_/write_queued_ flags admit each
  // entity at most once, so a slot for the clock always exists, unlike the
  // shared raw lane where a sweep in progress could fill the queue and starve a
  // mid-chain clock write.
  //
  // WHAT THIS DOES *NOT* PIN, and cannot. ENTITY_COUNT below is a literal, so
  // this exercises the lane mechanics for a correct count and says nothing
  // about how setup() derives that count. That gap was real: setup() sampled
  // entities_.size() one line ABOVE the VITOHOME_TIME_SYNC block that registers
  // the clock, reserved size() - 1, and rejected one due entity per boot on
  // VScotHO1_72 (2026-07-16) while this proof stayed green. The derivation
  // lives inside VitoHomeComponent::setup() and needs all of ESPHome, so it is
  // not reachable from a host proof; it is held instead by the ordering in
  // setup() and by VitoHomeComponent::lanes_sized_, which makes any
  // registration arriving after the sample loud rather than silent.
  //
  // Entities are modelled as int ids (the real lanes are
  // RingBuffer<VitoEntityBase *>); id 0 is the clock, 1..N are polled entities.
  constexpr int CLOCK = 0;
  constexpr int ENTITY_COUNT = 5;  // 4 polled entities + the clock

  RingBuffer<int> reads;
  RingBuffer<int> writes;
  check(reads.reserve(ENTITY_COUNT), "read lane reserved to entities_.size()");
  check(writes.reserve(ENTITY_COUNT), "write lane reserved to entities_.size()");

  // A poll cycle has the bus busy: every non-clock entity is queued.
  for (int e = 1; e < ENTITY_COUNT; e++)
    check(reads.push_back(e), "poll cycle queues an entity");
  check(reads.size() == 4, "four polls pending");

  // --- step 1: the sync read jumps the poll queue -------------------------
  // VitoClock::tick() -> request_priority_read(), which push_front()s. This is
  // what preserves the dispatch priority the raw lane used to provide: without
  // it the clock read would wait out a full poll cycle (~150 s on a real
  // catalog), which sync_on_boot would feel.
  check(reads.push_front(CLOCK), "sync read is pushed to the HEAD of the read lane");
  int front = -1;
  check(reads.try_front(front) && front == CLOCK, "clock is ahead of every pending poll");
  // 4 polls + the clock == 5 == capacity. The lane is exactly full: the ceiling
  // can be HIT but never exceeded, because the read_queued_ dedup flag stops
  // any entity being queued twice. Note what that does and does not show --
  // it shows the flags bound the lane at the entity count, not that setup()
  // reserves the right count (see the header note above).
  check(reads.full(), "lane exactly full: every entity queued once, clock included");
  check(reads.size() == ENTITY_COUNT, "no entity was displaced to make room");

  int dispatched = -1;
  check(hand_off(reads,
                 [&](int e) {
                   dispatched = e;
                   return true;
                 }) == Handoff::REMOVED,
        "engine accepts the clock read");
  check(dispatched == CLOCK, "the dispatched item was the clock");
  check(reads.size() == 4, "the pending polls are untouched behind it");

  // --- step 2: drift exceeded -> write ------------------------------------
  // handle_response() -> set_write_payload_() -> request_write(), which
  // push_back()s onto the write lane. Writes already preempt reads, so no
  // priority handling is needed here.
  check(writes.push_back(CLOCK), "drift correction queues the clock write");
  check(hand_off(writes,
                 [&](int e) {
                   dispatched = e;
                   return true;
                 }) == Handoff::REMOVED,
        "engine accepts the clock write");

  // --- step 3: verify via the ordinary write-ACK read-back ----------------
  // wants_read_back() is true, so the hub's ACK path calls
  // request_priority_read() for us -- the verify step is not bespoke code.
  check(reads.push_front(CLOCK), "write-ACK read-back pushes the clock to the head again");
  check(reads.try_front(front) && front == CLOCK, "verify read-back is ahead of the pending polls");
  check(hand_off(reads, [](int) { return true; }) == Handoff::REMOVED, "engine accepts the verify");
  check(reads.size() == 4, "chain completed; the poll backlog is still intact");

  // --- the starvation mode that the raw lane had, and this one cannot ------
  // Fill the read lane completely (every entity queued exactly once -- the
  // read_queued_ flag makes this the true ceiling), then confirm the clock is
  // ALREADY in it rather than being locked out. On the shared raw lane a burst
  // of unrelated SCAN work could occupy every slot and drop the clock.
  check(reads.push_front(CLOCK), "clock queued");
  check(reads.full(), "lane at capacity == entities_.size(), clock included");
  check(reads.try_front(front) && front == CLOCK, "a saturated poll backlog cannot displace the clock");
}

static void test_wraparound() {
  std::printf("== head/tail wraparound across the modulo boundary ==\n");
  // Capacity 3, many fill/drain cycles at a rotating offset so head_ and the
  // computed tail cross the capacity boundary in every position. An OOB slot
  // access from a bad modulo would trap under ASan; the value checks pin order.
  RingBuffer<int> q;
  check(q.reserve(3), "reserve(3) succeeds");
  int next = 0;
  int out = -1;
  for (int cycle = 0; cycle < 50; cycle++) {
    const int n = (cycle % 3) + 1;
    const int expect_first = next;
    for (int i = 0; i < n; i++)
      check(q.push_back(next++), "wrap: push");
    check(q.size() == static_cast<std::size_t>(n), "wrap: size after burst");
    for (int i = 0; i < n; i++) {
      check(q.try_pop_front(out) && out == expect_first + i, "wrap: FIFO value");
    }
    check(q.empty(), "wrap: drained");
  }

  // Interleaved push_front during wraparound: fill, pop one, prepend, ensure
  // the prepended element lands at the (wrapped) head slot, not out of bounds.
  check(q.push_back(100) && q.push_back(101) && q.push_back(102), "wrap: refill");
  check(q.try_pop_front(out) && out == 100, "wrap: head advances");
  check(q.push_front(200), "wrap: push_front reuses the freed slot");
  check(q.try_pop_front(out) && out == 200 && q.size() == 2, "wrap: prepended element pops first");
  check(q.try_pop_front(out) && out == 101, "wrap: order intact after wrapped push_front");
}

static void test_pod_element() {
  std::printf("== POD struct element (RawOp-shaped) ==\n");
  RingBuffer<Op> q;
  check(q.reserve(2), "reserve(2) succeeds");
  check(q.push_back(Op{0x1234, {0xDE, 0xAD, 0xBE, 0xEF}, true}), "first POD push succeeds");
  check(q.push_back(Op{0x5678, {0x01, 0x02, 0x03, 0x04}, false}), "second POD push succeeds");
  check(q.full(), "POD ring fills");
  Op op{};
  check(q.try_pop_front(op) && op.address == 0x1234 && op.bytes[0] == 0xDE && op.bytes[3] == 0xEF && op.is_write,
        "first POD element round-trips by trivial copy");
  check(q.try_pop_front(op) && op.address == 0x5678 && op.bytes[1] == 0x02 && !op.is_write,
        "second POD element round-trips");
}

static void test_hub_pattern() {
  std::printf("== hub dispatch pattern (schedule -> dispatch -> read-back) ==\n");
  // Mirror how the hub drives read_queue_: entities are appended by the poll
  // scheduler, handed to the engine via the hand-off (a busy engine
  // retains the front), and a write-ack read-back is prepended ahead of the
  // pending polls.
  RingBuffer<int> reads;
  check(reads.reserve(8), "reserve(8) succeeds");
  for (int e = 1; e <= 5; e++)
    check(reads.push_back(e), "poll cycle queues an entity");

  // First dispatch attempt: engine busy -> the front must survive.
  check(hand_off(reads, [](int) { return false; }) == Handoff::RETAINED, "busy engine retains the front entity");

  int dispatched = -1;
  check(hand_off(reads,
                 [&](int e) {
                   dispatched = e;
                   return true;
                 }) == Handoff::REMOVED &&
            dispatched == 1,
        "dispatch consumes the oldest poll");

  int out = -1;
  check(reads.try_front(out) && out == 2, "next poll moved up");
  check(reads.push_front(99), "a write ACKs -> read-back jumps the queue");
  check(reads.try_pop_front(out) && out == 99, "read-back is served before the remaining polls");
  check(reads.try_front(out) && out == 2 && reads.size() == 4, "remaining polls keep their order");
}

static void test_move_to_front() {
  std::printf("== move_to_front (read-back for an entity already queued) ==\n");
  RingBuffer<int> q;
  check(q.reserve(5), "reserve(5) succeeds");
  int out = -1;
  check(!q.move_to_front(1), "empty ring: nothing to move");
  for (int e = 1; e <= 4; e++)
    check(q.push_back(e), "queue 1..4");
  check(q.move_to_front(1), "already at the head: found");
  check(q.try_front(out) && out == 1 && q.size() == 4, "head unchanged, size unchanged");
  check(q.move_to_front(3), "move 3 (mid-queue) to the head");
  const int want[] = {3, 1, 2, 4};
  bool order = true;
  for (int w : want)
    order = order && q.try_pop_front(out) && out == w;
  check(order && q.empty(), "order is 3, 1, 2, 4: the rest keep their order");
  check(q.push_back(7) && q.push_back(8) && !q.move_to_front(9), "absent element: false");
  check(q.size() == 2 && q.try_front(out) && out == 7, "absent element: buffer unchanged");

  // Across the wrap: head_ sits at the end of the backing, the target is
  // physically before it.
  RingBuffer<int> w;
  check(w.reserve(4), "reserve(4) succeeds");
  for (int e = 0; e < 3; e++)
    check(w.push_back(e) && w.try_pop_front(out), "advance head_ to the last slot");
  for (int e = 10; e <= 13; e++)
    check(w.push_back(e), "fill across the wrap");
  check(w.move_to_front(13), "move the wrapped tail element");
  const int want_w[] = {13, 10, 11, 12};
  order = true;
  for (int x : want_w)
    order = order && w.try_pop_front(out) && out == x;
  check(order && w.empty(), "wrapped order is 13, 10, 11, 12");

  // The log-24 scenario: a poll cycle queued the writer behind other polls;
  // the write ACKs; siblings are prepended, then the writer's read-back must be
  // served FIRST, not after the cycle.
  RingBuffer<int> reads;
  check(reads.reserve(8), "reserve(8) succeeds");
  const int WRITER = 42;
  for (int e : {1, 2, WRITER, 3, 4})
    check(reads.push_back(e), "poll cycle queues the writer mid-lane");
  check(reads.push_front(50) && reads.push_front(51), "sibling refresh prepends two siblings");
  check(reads.move_to_front(WRITER), "writer's read-back moves its queued poll");
  check(reads.try_pop_front(out) && out == WRITER, "the writer's read-back is served first");
  check(reads.size() == 6, "no duplicate: one copy of the writer");
}

// The hub's address-space affinity: after a GFA read, the next queued GFA read
// goes first (vitohome.cpp, dispatch_next_), here "odd = GFA".
static void test_move_first_to_front_if() {
  std::printf("== move_first_to_front_if (address-space affinity) ==\n");
  auto odd = [](int v) { return v % 2 != 0; };
  RingBuffer<int> q;
  check(q.reserve(4), "reserve(4) succeeds");
  int out = -1;
  check(!q.move_first_to_front_if(odd), "empty ring: nothing to move");
  for (int e = 0; e < 3; e++)
    check(q.push_back(e) && q.try_pop_front(out), "advance head_ to the last slot");
  for (int e : {10, 12, 13, 15})
    check(q.push_back(e), "fill across the wrap");
  check(q.move_first_to_front_if(odd), "the first match (13) moves");
  const int want[] = {13, 10, 12, 15};
  bool order = true;
  for (int w : want)
    order = order && q.try_pop_front(out) && out == w;
  check(order && q.empty(), "order is 13, 10, 12, 15: only the first match moved");
  check(q.push_back(2) && q.push_back(4) && !q.move_first_to_front_if(odd), "no match: false");
  check(q.size() == 2 && q.try_front(out) && out == 2, "no match: buffer unchanged");
}

// The hand-off holds no lock, so what it triggers may use the same ring: a
// FAILED raw result is published from inside it, and an automation on that
// result queues the next raw operation. Under consume_front_if() that was a
// deadlock on ESP32.
static void test_hand_off_may_reenter() {
  std::printf("== the hand-off may queue onto its own ring ==\n");
  RingBuffer<int> rb;
  check(rb.reserve(4) && rb.push_back(1), "one element queued");
  int out = -1;
  check(hand_off(rb, [&rb](int) { return rb.push_back(2); }) == Handoff::REMOVED,
        "push_back from inside the hand-off succeeds");
  check(rb.size() == 1 && rb.try_front(out) && out == 2, "the handed-off item is gone, the new one is queued");
  check(hand_off(rb,
                 [&rb](int) {
                   (void) rb.push_back(3);
                   return false;
                 }) == Handoff::RETAINED,
        "a refused hand-off may queue too");
  check(rb.size() == 2 && rb.try_front(out) && out == 2, "the refused item is still the head");

  // drop_front() on an empty ring is a no-op.
  RingBuffer<int> empty;
  check(empty.reserve(2), "reserve(2) succeeds");
  empty.drop_front();
  check(empty.empty() && empty.push_back(5) && empty.try_front(out) && out == 5, "drop_front on empty: no-op");
}

// A predicate still runs under the lock (move_first_to_front_if), so one that
// queues onto its own ring takes the lock again: on ESP32 a deadlock. The host
// stand-in aborts instead; run it in a child and expect the abort.
static void test_reentry_is_caught() {
  std::fflush(stdout);
  const pid_t pid = fork();
  if (pid == 0) {
    RingBuffer<int> rb;
    if (!rb.reserve(4) || !rb.push_back(1))
      _exit(2);
    (void) rb.move_first_to_front_if([&rb](int) {
      (void) rb.push_back(2);  // re-entry
      return true;
    });
    _exit(0);  // not reached when the guard works
  }
  int status = 0;
  waitpid(pid, &status, 0);
  check(WIFSIGNALED(status) && WTERMSIG(status) == SIGABRT, "re-entering a ring from a locked predicate aborts");
}

static void test_remove() {
  std::printf("== remove (read coalescing: a waiting entity leaves the lane) ==\n");
  RingBuffer<int> q;
  check(q.reserve(5), "reserve(5) succeeds");
  int out = -1;
  check(!q.remove(1), "empty ring: nothing to remove");
  for (int e = 1; e <= 5; e++)
    check(q.push_back(e), "queue 1..5");
  check(!q.remove(9), "absent element: false");
  check(q.size() == 5, "absent element: buffer unchanged");
  check(q.remove(3), "remove 3 (mid-queue)");
  check(q.remove(1), "remove 1 (the head)");
  check(q.remove(5), "remove 5 (the tail)");
  check(q.size() == 2, "three gone, two left");
  check(q.try_pop_front(out) && out == 2 && q.try_pop_front(out) && out == 4 && q.empty(),
        "the rest keep their order: 2, 4");

  // Across the wrap: head_ ends up at the last slot of the backing, so the
  // removed element sits past the wrap point.
  RingBuffer<int> w;
  check(w.reserve(4), "reserve(4) succeeds");
  for (int e = 1; e <= 4; e++)
    check(w.push_back(e), "fill 1..4");
  check(w.try_pop_front(out) && w.try_pop_front(out) && w.try_pop_front(out), "drain three: head at slot 3");
  check(w.push_back(5) && w.push_back(6) && w.push_back(7), "refill across the wrap: 4, 5, 6, 7");
  check(w.remove(6), "remove 6 (past the wrap)");
  check(w.push_back(8), "the freed slot is usable again");
  const int want[] = {4, 5, 7, 8};
  bool order = true;
  for (int v : want)
    order = order && w.try_pop_front(out) && out == v;
  check(order && w.empty(), "order is 4, 5, 7, 8");

  // A single-slot ring.
  RingBuffer<int> one;
  check(one.reserve(1) && one.push_back(42), "one slot, one element");
  check(one.remove(42) && one.empty(), "removed; empty");
  check(one.push_back(43) && one.try_pop_front(out) && out == 43, "still usable");
}

int main() {
  test_remove();
  test_unreserved();
  test_reserve_one_shot();
  test_fifo_and_full();
  test_push_front();
  test_hand_off();
  test_clock_chain_on_entity_lanes();
  test_wraparound();
  test_pod_element();
  test_hub_pattern();
  test_move_to_front();
  test_move_first_to_front_if();
  test_hand_off_may_reenter();
  test_reentry_is_caught();
  std::printf("ring_buffer proof: %d failure(s)\n", g_fail);
  return g_fail == 0 ? 0 : 1;
}
