// Proof: a value in several cells (parts_read.h), as the GWG burner hours:
// hundreds at 0x18, units at 0x17. The sequence reads hundreds, units,
// hundreds, and takes the value only when the hundreds read the same twice,
// so a carry between the reads is never published.
#include <cstdint>
#include <cstdio>

#include "parts_read.h"

using namespace esphome::vitohome;
using Step = PartsSequence::Step;

static int failures = 0;

static void check(const char *what, bool cond) {
  printf("  [%s] %s\n", cond ? "PASS" : "FAIL", what);
  if (!cond)
    failures++;
}

static PartsSequence burner_hours() {
  PartsSequence s;
  s.add_part(100);
  s.add_part(1);
  return s;
}

static bool reads(Step step, uint8_t part) { return step.kind == Step::READ && step.part == part; }
static bool publishes(Step step, uint64_t value) { return step.kind == Step::PUBLISH && step.value == value; }

int main() {
  printf("proof_parts_read: two parts\n");
  {
    PartsSequence s = burner_hours();
    check("the hundreds ask for the units", reads(s.on_answer(0, 100), 1));
    check("the units ask for the hundreds again", reads(s.on_answer(1, 29), 0));
    check("the same hundreds publish 100 x 100 + 29", publishes(s.on_answer(0, 100), 10029));
    check("the sequence is done", !s.running());
  }
  {
    // 94|99 -> 95|00 between the first hundreds and the units: units 00 with
    // the old hundreds would read 9400.
    PartsSequence s = burner_hours();
    s.on_answer(0, 94);
    s.on_answer(1, 0);
    check("a carry after the first hundreds reads the units again", reads(s.on_answer(0, 95), 1));
    check("the new units ask for the hundreds once more", reads(s.on_answer(1, 0), 0));
    check("then the value is 9500", publishes(s.on_answer(0, 95), 9500));
  }
  {
    // The carry before the first hundreds is no carry for the sequence.
    PartsSequence s = burner_hours();
    s.on_answer(0, 95);
    s.on_answer(1, 0);
    check("a value read after the carry publishes at once", publishes(s.on_answer(0, 95), 9500));
  }
  {
    PartsSequence s = burner_hours();
    check("units of 100 are no digit", s.on_answer(0, 94).kind == Step::READ && s.on_answer(1, 100).kind == Step::FAIL);
    check("a failed sequence is idle", !s.running());
  }
  {
    PartsSequence s = burner_hours();
    check("an answer for the units alone is ignored", s.on_answer(1, 5).kind == Step::IGNORE);
    s.on_answer(0, 10);
    check("a poll of the hundreds mid-sequence starts again", reads(s.on_answer(0, 11), 1));
    check("and publishes with the newer hundreds", publishes(s.on_answer(1, 2), 0) == false);
    check("after the second hundreds", publishes(s.on_answer(0, 11), 1102));
  }
  {
    PartsSequence s = burner_hours();
    s.on_answer(0, 10);
    check("a failed units read fails", s.on_error(1).kind == Step::FAIL && !s.running());
    check("a failed poll of the hundreds fails", s.on_error(0).kind == Step::FAIL);
    check("a stale units error while idle is ignored", s.on_error(1).kind == Step::IGNORE);
  }
  {
    // Hundreds that change on every read never settle.
    PartsSequence s = burner_hours();
    s.on_answer(0, 1);
    s.on_answer(1, 0);
    Step step = s.on_answer(0, 2);
    s.on_answer(1, 0);
    step = s.on_answer(0, 3);
    check("the second mismatch reads again", reads(step, 1));
    s.on_answer(1, 0);
    check("the third mismatch fails", s.on_answer(0, 4).kind == Step::FAIL);
  }

  printf("proof_parts_read: three parts\n");
  {
    PartsSequence s;
    s.add_part(10000);
    s.add_part(100);
    s.add_part(1);
    s.on_answer(0, 1);
    s.on_answer(1, 5);
    s.on_answer(2, 0);
    check("the second reads cover the middle part", reads(s.on_answer(0, 1), 1));
    // 1|05|99 -> 1|06|00 between the middle part and the last.
    check("a carry into the middle part reads again", reads(s.on_answer(1, 6), 0));
    s.on_answer(0, 1);
    s.on_answer(1, 6);
    s.on_answer(2, 0);
    s.on_answer(0, 1);
    check("then the value is 10600", publishes(s.on_answer(1, 6), 10600));
  }
  {
    PartsSequence s;
    check("four parts fit", s.add_part(1000) && s.add_part(100) && s.add_part(10) && s.add_part(1));
    check("a fifth does not", !s.add_part(1));
    PartsSequence z;
    check("a zero factor does not", !z.add_part(0));
  }

  if (failures != 0) {
    printf("proof_parts_read: %d FAILED\n", failures);
    return 1;
  }
  printf("proof_parts_read: all checks passed\n");
  return 0;
}
