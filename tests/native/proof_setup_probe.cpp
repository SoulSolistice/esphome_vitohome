// Proof: the setup probe's record and its finder-link encoding (setup_probe.h).
// The catalog editor decodes pv the other way round (web/editor.js), so the
// byte layout is pinned here: two bits per read, first read in the top bits,
// then the answered reads' bytes, base64url without padding.
#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>

#include "setup_probe.h"

using namespace esphome::vitohome;

static int failures = 0;

static void check(const char *what, bool cond) {
  printf("  [%s] %s\n", cond ? "PASS" : "FAIL", what);
  if (!cond)
    failures++;
}

static void gwg_panel() {
  printf("proof_setup_probe: GWG operating unit\n");
  check("0E 0E 03 is a BES", gwg_panel_name(0x0E0E03) != nullptr && std::string(gwg_panel_name(0x0E0E03)) == "BES");
  check("01 E6 03, a BES plugged back in, is a BES",
        gwg_panel_name(0x01E603) != nullptr && std::string(gwg_panel_name(0x01E603)) == "BES");
  check("0F 0F 0F is a BEM", gwg_panel_name(0x0F0F0F) != nullptr && std::string(gwg_panel_name(0x0F0F0F)) == "BEM");
  check("a counter without a panel names none", gwg_panel_name(0x0A050F) == nullptr);
  check("a counter at 0F 0F with 0x67 03 is a BES", gwg_panel_hw(0x0F0F03, 0x01) == 0x02);
  check("0E 0E with 0x67 0F names none", gwg_panel_name(0x0E0E0F) == nullptr);
  check("unread names none", gwg_panel_name(-1) == nullptr);
  check("a BES turns hardware index 0x01 into 0x02", gwg_panel_hw(0x0E0E03, 0x01) == 0x02);
  check("a BEM keeps 0x01", gwg_panel_hw(0x0F0F0F, 0x01) == 0x01);
  check("a BEM turns 0x02 into 0x01", gwg_panel_hw(0x0F0F0F, 0x02) == 0x01);
  check("an unread index takes the panel's", gwg_panel_hw(0x0E0E03, -1) == 0x02);
  check("0x08 (VWMS) stays", gwg_panel_hw(0x0E0E03, 0x08) == 0x08);
  check("no panel keeps the index", gwg_panel_hw(0x0A050F, 0x01) == 0x01 && gwg_panel_hw(-1, -1) == -1);
}

int main() {
  gwg_panel();
  printf("proof_setup_probe: record and encoding\n");

  check("base64url of 'Man' is TWFu",
        SetupProbeRecord::base64url(reinterpret_cast<const uint8_t *>("Man"), 3) == "TWFu");
  check("base64url of 'Ma' has no padding",
        SetupProbeRecord::base64url(reinterpret_cast<const uint8_t *>("Ma"), 2) == "TWE");
  const uint8_t high[] = {0xFB, 0xFF};
  check("base64url uses - and _", SetupProbeRecord::base64url(high, 2) == "-_8");

  static const SetupProbeRead reads[] = {{0x7700, 1}, {0x7754, 1}, {0x572E, 2}, {0x2520, 1}, {0x3520, 1}};
  static const SetupProbeList list{0x20CB, "20CB-abcdef", reads, 5};
  SetupProbeRecord record;
  record.begin(&list);
  check("not done at the start", !record.done());
  check("first read is 0x7700", record.next().address == 0x7700 && record.next().length == 1);

  const uint8_t scheme = 0x06;
  record.answer(&scheme, 1);                 // answered
  record.fail(ProbeOutcome::REFUSED);        // error frame
  const uint8_t ext[] = {0x01, 0x00, 0xAA};  // longer than asked: the first two count
  record.answer(ext, 3);
  const uint8_t short_answer[] = {0x02};
  record.answer(short_answer, 0);  // short: silence
  record.fail(ProbeOutcome::SILENT);
  check("done after five reads", record.done());
  check("two answered", record.answered() == 2);

  // Outcomes 0,1,0,2,2 -> 00 01 00 10 | 10 000000 = 0x12 0x80; bytes 06 01 00.
  const uint8_t expect[] = {0x12, 0x80, 0x06, 0x01, 0x00};
  check("pv layout", record.encode() == SetupProbeRecord::base64url(expect, sizeof(expect)));
  check("pv is EoAGAQA", record.encode() == "EoAGAQA");

  record.answer(&scheme, 1);
  check("an answer after the last read is ignored", record.encode() == "EoAGAQA");

  std::vector<SetupProbeList> lists{{0x20C2, "a", reads, 1}, {-1, "any", reads, 1}, {0x20CB, "b", reads, 1}};
  check("own list wins", pick_setup_probe_list(lists, 0x20CB)->id == std::string("b"));
  check("default for an unknown id", pick_setup_probe_list(lists, 0x2098)->id == std::string("any"));
  std::vector<SetupProbeList> none{{0x20C2, "a", reads, 1}};
  check("no list without a default", pick_setup_probe_list(none, 0x2098) == nullptr);

  SetupProbeRecord empty;
  empty.begin(nullptr);
  check("no list is done at once", empty.done());

  printf("%s (%d failure(s))\n", failures ? "FAILED" : "OK", failures);
  return failures ? 1 : 0;
}
