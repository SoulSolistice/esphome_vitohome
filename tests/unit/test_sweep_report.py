"""scripts/sweep_report.py -- a sweep program's log (example/diagnostics/sweep-*.yaml).

The parser takes the protocol and the identification from the header, files
each `Raw:` result under its address (and, under GWG, the mode of the last
`sweep v1 mode` line), splits a block read into bytes, and tells a P300
refusal (error 01) from other failures. Served: P300 answered; KW and GWG
any byte but 0xFF.
"""

import os
import sys

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SCRIPTS = os.path.join(_REPO_ROOT, "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import sweep_report as sr  # noqa: E402

P300 = """\
[07:06:45.900][I][diag:019]: report v1 program=sweep-p300/1 protocol=P300 esphome=2026.11.0 source=x sha=0123 \
device="0x20CB (VScotHO1) HW=0x03 SW=0x51 GFA=0x24 (NEC)"
[07:06:47.691][I][sweep:120]: sweep v1 start protocol=P300 pages=1 length=1
\x1b[0;32m[07:22:25.946][I][vitohome:429]: Raw: 0x7700: 01  u=1 i=1\x1b[0m
[07:22:26.179][W][vitohome:448]: Raw: 0x7702: read FAILED (device error, code 01)
[07:22:26.300][W][vitohome:448]: Raw: 0x7703: read FAILED (timeout)
[07:22:26.400][I][vitohome:429]: Raw: 0x77FF: FF  u=255 i=-1
[07:43:15.805][I][sweep:150]: sweep v1 done reads=256 s=2188
"""

KW = """\
[10:00:00.100][I][diag:019]: report v1 program=sweep-kw/1 protocol=KW esphome=2026.11.0 source=x sha=0123 \
device="0x20CB (VScotHO1) HW=0x03 SW=0x51"
[10:00:01.000][I][vitohome:429]: Raw: 0x0800: 12 FF 34 00  u=3539861522
"""

GWG = """\
[10:00:00.100][I][diag:019]: report v1 program=sweep-gwg/1 protocol=GWG esphome=2026.11.0 source=x sha=0123 \
device="0x2053 HW=0x01 SW=0x1E"
[10:00:01.000][I][sweep:120]: sweep v1 mode physical (1/2, 0 s)
[10:00:01.100][I][vitohome:429]: Raw: 0x0005: 3C  u=60 i=60
[10:00:01.200][I][vitohome:429]: Raw: 0x0006: FF  u=255 i=-1
[10:00:05.000][I][sweep:120]: sweep v1 mode eeprom (2/2, 4 s)
[10:00:05.100][I][vitohome:429]: Raw: 0x0005: 50  u=80 i=80
[10:00:05.200][W][vitohome:448]: Raw: 0x0007: read FAILED (timeout)
"""


def test_p300_header_results_and_refusals():
    sweep = sr.parse_log(P300.splitlines())
    assert sweep.protocol == "P300"
    assert sweep.ident == (0x20CB, 0x03, 0x51, None)
    assert sweep.bytes_at == {("", 0x7700): 0x01, ("", 0x77FF): 0xFF}
    assert sweep.refused == {("", 0x7702)}
    assert sweep.failed == {("", 0x7703): "timeout"}
    assert sweep.done == (256, 2188)


def test_p300_serves_what_answered_even_0xff():
    sweep = sr.parse_log(P300.splitlines())
    assert sr.served(sweep, ("", 0x77FF))
    assert sr.absent(sweep, ("", 0x7702))
    assert not sr.absent(sweep, ("", 0x7703))


def test_kw_block_read_splits_into_bytes_and_0xff_is_not_served():
    sweep = sr.parse_log(KW.splitlines())
    assert sweep.protocol == "KW"
    assert [sweep.bytes_at[("", 0x0800 + i)] for i in range(4)] == [0x12, 0xFF, 0x34, 0x00]
    assert sr.served(sweep, ("", 0x0800))
    assert not sr.served(sweep, ("", 0x0801))
    assert sr.absent(sweep, ("", 0x0801))
    assert sr.served(sweep, ("", 0x0803))


def test_gwg_results_fall_under_the_last_mode():
    sweep = sr.parse_log(GWG.splitlines())
    assert sweep.protocol == "GWG"
    assert sweep.ident == (0x2053, 0x01, 0x1E, None)
    assert sweep.modes == ["physical", "eeprom"]
    assert sweep.bytes_at[("physical", 0x05)] == 0x3C
    assert sweep.bytes_at[("eeprom", 0x05)] == 0x50
    assert not sr.served(sweep, ("physical", 0x06))
    assert sweep.failed == {("eeprom", 0x07): "timeout"}


def test_read_mode_by_protocol():
    assert sr.read_mode("P300", "Virtual_READ") == ""
    assert sr.read_mode("KW", "virtual_read") == ""
    assert sr.read_mode("P300", "GFA_READ") is None
    assert sr.read_mode("GWG", "EEPROM_READ") == "eeprom"
    assert sr.read_mode("GWG", "Physical_READ") == "physical"
    assert sr.read_mode("GWG", "KMBUS_RAM_READ") is None


def _ev(tech, address, **over):
    from vitocatalog.models import Event

    kw = {
        "id": "1",
        "name": tech,
        "tech": tech,
        "token": f"{tech}~0x{address:04X}",
        "address": address,
        "conversion": "NoConversion",
        "access_type": 3,
        "block_length": 2,
        "byte_length": 2,
        "byte_position": 0,
        "bit_length": 0,
        "bit_position": 0,
        "lower": "0",
        "upper": "100",
        "stepping": "1",
        "fc_read": "Virtual_READ",
        "fc_write": "Virtual_WRITE",
    }
    kw.update(over)
    return Event(**kw)


def test_left_out_reason_names_the_profile_rule():
    lon = sr.left_out_reason(_ev("nviHCC1_FlowSetpt", 0xA403, conversion="Div100"), "P300")
    assert lon.startswith("LON input")
    assert "`--profile full`: emits it" in lon
    date = sr.left_out_reason(_ev("FerienBeginnA1M1", 0x2309, conversion="DateBCD", block_length=8, byte_length=8), "P300")
    assert date == "DateBCD is not numeric; `--profile full`: DateBCD (date -> custom decode)"
    blob = sr.left_out_reason(_ev("Neuron_ID", 0xA009, access_type=1, block_length=6, byte_length=6), "P300")
    assert "custom decode" in blob
    assert "profile" not in blob
