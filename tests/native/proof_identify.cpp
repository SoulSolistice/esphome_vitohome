// The device identification (identify.h): which reads it makes, in which
// order, what each answer or failure leaves, and the log line and finder link
// it gives. The answers and log lines are those of units in the field: a
// VScotHO1 (P300), and the GWG 0x2053 units of issue #35.
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "identify.h"

using namespace esphome::vitohome;
using Step = IdentSequence::Step;
using Bytes = std::vector<uint8_t>;

namespace {

int g_fail = 0;

void check(bool ok, const char *what) {
  std::printf("  %-70s %s\n", what, ok ? "ok" : "FAIL");
  if (!ok)
    ++g_fail;
}

bool reads(const IdentSequence &s, uint16_t address, uint8_t length) {
  return s.read().address == address && s.read().length == length;
}

void answer(IdentSequence &s, const Bytes &data) { s.answer(data.data(), static_cast<uint8_t>(data.size())); }

std::string url(const DeviceIdent &id) {
  char buffer[CATALOG_FINDER_URL_SIZE];
  return ident_finder_url(id, buffer, sizeof(buffer)) ? std::string(buffer) : std::string("(none)");
}

const std::string FINDER = CATALOG_FINDER_URL;

}  // namespace

int main() {
  // --- A: P300, the VScotHO1 ------------------------------------------------
  std::printf("-- A: a VScotHO1 on P300 --\n");
  {
    IdentSequence s(false);
    check(s.step() == Step::IDLE && !s.running() && s.read().length == 0, "A: idle before start(), no read due");
    s.start();
    check(reads(s, 0x00F8, 4), "A: 0x00F8, 4 bytes first");
    answer(s, {0x20, 0xCB, 0x03, 0x51});
    check(reads(s, 0x7650, 1), "A: 20 CB 03 51, then the burner control at 0x7650");
    answer(s, {0x24});
    check(reads(s, 0x00F0, 2), "A: 24, then F0 at 0x00F0, 2 bytes");
    s.fail();
    check(s.done() && !s.running(), "A: F0 refused (error frame): done");
    const DeviceIdent &id = s.ident();
    check(id.device() == 0x20CB && id.hw == 0x03 && id.sw == 0x51 && id.gfa == 0x24 && id.f0 < 0 && id.panel < 0,
          "A: 0x20CB, HW 03, SW 51, GFA 24, no F0, no panel");
    check(ident_text(id) == "0x20CB (VScotHO1) HW=0x03 SW=0x51 GFA=0x24 (NEC)",
          "A: logged as on the unit: 0x20CB (VScotHO1) HW=0x03 SW=0x51 GFA=0x24 (NEC)");
    check(url(id) == FINDER + "?id=20CB&hw=03&sw=51&gfa=24", "A: the finder URL ?id=20CB&hw=03&sw=51&gfa=24");
  }

  // --- B: KW's fill ---------------------------------------------------------
  std::printf("-- B: KW, addresses the unit lacks --\n");
  {
    IdentSequence s(false);
    s.start();
    answer(s, {0x20, 0xCB, 0x03, 0x51});
    answer(s, {0xFF});
    check(s.ident().gfa < 0 && reads(s, 0x00F0, 2), "B: FF at 0x7650 is no chip");
    answer(s, {0xFF, 0xFF});
    check(s.done() && s.ident().f0 < 0, "B: FF FF at 0x00F0 is no F0");
    check(ident_text(s.ident()) == "0x20CB (VScotHO1) HW=0x03 SW=0x51", "B: 0x20CB (VScotHO1) HW=0x03 SW=0x51");
    IdentSequence z(false);
    z.start();
    answer(z, {0x20, 0xCB, 0x03, 0x51});
    answer(z, {0x00});
    check(z.ident().gfa < 0, "B: 00 at 0x7650 (an unprogrammed cell) is no chip either");
  }

  // --- C: F0 ----------------------------------------------------------------
  std::printf("-- C: an extended identification --\n");
  {
    IdentSequence s(false);
    s.start();
    answer(s, {0x20, 0xCB, 0x01, 0xC8});
    answer(s, {0x24});
    answer(s, {0x1E, 0x00});
    check(ident_text(s.ident()) == "0x20CB (VScotHO1) HW=0x01 SW=0xC8 GFA=0x24 (NEC) F0=0x1E00",
          "C: 1E 00 at 0x00F0: F0=0x1E00, register order");
    check(url(s.ident()) == FINDER + "?id=20CB&hw=01&sw=C8&gfa=24&f0=1E00", "C: &f0=1E00");
    IdentSequence z(false);
    z.start();
    answer(z, {0x20, 0xCB, 0x01, 0xC8});
    answer(z, {0x24});
    answer(z, {0x00, 0x00});
    check(z.ident().f0 == 0, "C: 00 00 is a value");
    IdentSequence one(false);
    one.start();
    answer(one, {0x20, 0xCB, 0x01, 0xC8});
    answer(one, {0x24});
    answer(one, {0x1E});
    check(one.done() && one.ident().f0 < 0, "C: one byte of two: no F0");
  }

  // --- D: the fallback to single bytes --------------------------------------
  std::printf("-- D: a short answer to the 4-byte read --\n");
  {
    IdentSequence s(false);
    s.start();
    answer(s, {0x20, 0xCB});
    check(reads(s, 0x00F8, 1), "D: two bytes of four: 0x00F8 alone");
    answer(s, {0x20});
    check(reads(s, 0x00F9, 1), "D: then 0x00F9");
    answer(s, {0xCB});
    check(reads(s, 0x00FA, 1), "D: then 0x00FA");
    answer(s, {0x03});
    check(reads(s, 0x00FB, 1), "D: then 0x00FB");
    s.fail();
    check(reads(s, 0x7650, 1), "D: 0x00FB failed: on to the burner control");
    s.fail();
    s.fail();
    check(s.done(), "D: 0x7650 and 0x00F0 failed: done");
    check(ident_text(s.ident()) == "0x20CB (VScotHO1) HW=0x03",
          "D: 0x20CB (VScotHO1) HW=0x03, the software index unknown");
    check(url(s.ident()) == FINDER + "?id=20CB&hw=03", "D: ?id=20CB&hw=03");
  }

  // --- E: nothing answers ---------------------------------------------------
  std::printf("-- E: a silent device --\n");
  {
    IdentSequence s(false);
    s.start();
    int steps = 0;
    while (s.running() && steps < 20) {
      s.fail();
      ++steps;
    }
    check(s.done() && steps == 7, "E: seven reads, each failed: done");
    check(!s.ident().known() && s.ident().device() < 0, "E: no device id");
    check(ident_text(s.ident()) == "unknown (identification reads failed)", "E: logged as unknown");
    check(url(s.ident()) == "(none)", "E: no finder URL");
    IdentSequence n(false);
    n.start();
    n.answer(nullptr, 4);
    check(reads(n, 0x00F8, 1), "E: an answer without data is a short one");
  }

  // --- F: GWG, the VBES of #35 ----------------------------------------------
  std::printf("-- F: GWG 0x2053 with a BES --\n");
  {
    IdentSequence s(true);
    s.start();
    check(reads(s, 0x00F8, 4) && !s.xram(), "F: 0x00F8, 4 bytes first");
    answer(s, {0x20, 0x53, 0x01, 0x1E});
    check(reads(s, GWG_PANEL_ADDRESS, 2) && s.xram(), "F: 20 53 01 1E: the operating unit, XRAM 0x10, 2 bytes");
    answer(s, {0x0E, 0x0E});
    check(reads(s, GWG_PANEL_TYPE_ADDRESS, 1) && s.xram(), "F: 0E 0E, then XRAM 0x67");
    answer(s, {0x03});
    check(s.done() && s.ident().panel == 0x0E0E03 && s.ident().gfa < 0 && s.ident().f0 < 0,
          "F: 03: done, panel 0E0E03, no burner control or F0 asked");
    check(ident_text(s.ident()) == "0x2053 (GWG_VBES) HW=0x01 SW=0x1E PANEL=0x0E0E03 (BES)",
          "F: 0x2053 (GWG_VBES) HW=0x01 SW=0x1E PANEL=0x0E0E03 (BES)");
    check(url(s.ident()) == FINDER + "?id=2053&hw=01&sw=1E&panel=0E0E03", "F: ?id=2053&hw=01&sw=1E&panel=0E0E03");
  }

  // --- G: GWG without the panel ---------------------------------------------
  std::printf("-- G: GWG, the panel read failing --\n");
  {
    IdentSequence s(true);
    s.start();
    answer(s, {0x20, 0x53, 0x01, 0x7A});
    s.fail();
    check(s.done() && s.ident().panel < 0, "G: XRAM 0x10 failed: done, no panel");
    check(ident_text(s.ident()) == "0x2053 (GWG_VBEM) HW=0x01 SW=0x7A", "G: 0x2053 (GWG_VBEM) HW=0x01 SW=0x7A");
    IdentSequence t(true);
    t.start();
    answer(t, {0x20, 0x53, 0x01, 0x7A});
    answer(t, {0x0E, 0x0E});
    t.fail();
    check(t.done() && t.ident().panel < 0, "G: 0x67 failed: no panel, not half a one");
    IdentSequence u(true);
    u.start();
    answer(u, {0x20, 0x53, 0x01, 0x7A});
    answer(u, {0x0E});
    check(u.done() && u.ident().panel < 0, "G: one byte of two at 0x10: done, no panel");
    IdentSequence other(true);
    other.start();
    answer(other, {0x20, 0x54, 0x01, 0x10});
    check(other.done(), "G: 0x2054: done after the software index");
    check(ident_text(other.ident()) == "0x2054 (GWG_BT2) HW=0x01 SW=0x10", "G: 0x2054 (GWG_BT2)");
  }

  // --- H: again on link-up ---------------------------------------------------
  std::printf("-- H: a second identification --\n");
  {
    IdentSequence s(true);
    s.start();
    answer(s, {0x20, 0x53, 0x01, 0x1E});
    answer(s, {0x0E, 0x0E});
    answer(s, {0x03});
    s.start();
    check(reads(s, 0x00F8, 4) && s.ident().panel < 0 && s.ident().device() == 0x2053,
          "H: start() again: from 0x00F8, the panel cleared, the id kept until read anew");
    s.fail();
    s.fail();
    answer(s, {0x54});
    check(s.ident().device() == 0x2054, "H: a field read anew replaces the old");
  }

  // --- I: names --------------------------------------------------------------
  std::printf("-- I: family and chip names --\n");
  {
    check(std::strcmp(ident_family_name(0x2053, 0x08), "GWG_VWMS") == 0 &&
              std::strcmp(ident_family_name(0x2053, 0x10), "GWG_VBT2") == 0 &&
              std::strcmp(ident_family_name(0x2053, -1), "GWG") == 0,
          "I: 0x2053 by hardware index: 08 VWMS, 10 VBT2, unread GWG");
    check(ident_family_name(0x1234) == nullptr, "I: an id not seen on the wire: no name");
    DeviceIdent id;
    id.group = 0x12;
    id.controller = 0x34;
    id.gfa = 0x99;
    check(ident_text(id) == "0x1234 GFA=0x99", "I: no family, an unnamed chip: the bytes alone");
    id.gfa = 0x41;
    check(ident_text(id) == "0x1234 GFA=0x41 (ÖFA)", "I: 0x41 the oil burner control");
  }

  // --- J: the whole link ------------------------------------------------------
  std::printf("-- J: the finder link --\n");
  {
    DeviceIdent id;
    id.group = 0xFF;
    id.controller = 0xFF;
    id.hw = 0xFF;
    id.sw = 0xFF;
    id.gfa = 0xFF;
    id.f0 = 0xFFFF;
    id.panel = 0xFFFFFF;
    check(url(id) == FINDER + "?id=FFFF&hw=FF&sw=FF&gfa=FF&f0=FFFF&panel=FFFFFF",
          "J: every field at its widest fits CATALOG_FINDER_URL_SIZE");

    IdentSequence s(false);
    s.start();
    answer(s, {0x20, 0xCB, 0x03, 0x51});
    answer(s, {0x24});
    s.fail();
    SetupProbeRecord probe;
    check(ident_finder_link(s.ident(), probe) == FINDER + "?id=20CB&hw=03&sw=51&gfa=24",
          "J: without a probe list: the URL");
    const SetupProbeRead list_reads[] = {{0x7700, 1}, {0x7754, 1}};
    const SetupProbeList list{0x20CB, "20CB-test", list_reads, 2};
    probe.begin(&list);
    const uint8_t coding = 0x01;
    probe.answer(&coding, 1);
    check(ident_finder_link(s.ident(), probe).empty(), "J: while the probe runs: none");
    probe.fail(ProbeOutcome::REFUSED);
    check(
        ident_finder_link(s.ident(), probe) == FINDER + "?id=20CB&hw=03&sw=51&gfa=24&pl=20CB-test&pv=" + probe.encode(),
        "J: after it: &pl= the list, &pv= its bytes");
    check(ident_finder_link(DeviceIdent{}, probe).empty(), "J: without a device id: none");
  }

  std::printf("identification: %d failure(s)\n", g_fail);
  return g_fail == 0 ? 0 : 1;
}
