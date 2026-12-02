"""ESPHome component for Viessmann Optolink.

P300 (VS2) and KW (VS1) are confirmed on hardware. GWG is build-time selectable
(protocol_select.h); its reads are confirmed on three units, of its writes only
EEPROM writes, on one (docs/gwg_protocol.md). Platforms:
sensor, binary_sensor, text_sensor, number, select, switch, text, button,
climate and event. The component decodes and encodes raw Optolink payloads
itself (see ``decode.h``); its engine (``optolink_*.h``) only moves bytes.

Why the component decodes rather than using engine converters -- VitoWiFi,
which the engine began as, has a converter layer, which was dropped because:
  * its accessor returned a tagless union with no record of which member was
    written, so reading the wrong member silently returned garbage; and
  * it did all converter math in float32, which loses precision for 4-byte
    counters (uint32 -> float drops bits above 2**24).
``decode.h`` extracts the integer in int64/uint64, scales in double, and only
narrows the *final* value to the float32 ESPHome state requires.
"""

from dataclasses import dataclass
import logging
import math
from pathlib import Path
import subprocess

from esphome import automation
import esphome.codegen as cg
from esphome.components import time as time_, uart
from esphome.components.const import CONF_STOP_BITS
import esphome.config_validation as cv
from esphome.const import (
    CONF_ADDRESS,
    CONF_BAUD_RATE,
    CONF_ID,
    CONF_INTERVAL,
    CONF_LENGTH,
    CONF_NAME,
    CONF_PROTOCOL,
    CONF_TIME_ID,
    CONF_UART_ID,
    CONF_UPDATE_INTERVAL,
    __version__ as ESPHOME_VERSION,
)
from esphome.core import CORE, ID, CoroPriority, Version, coroutine_with_priority
import esphome.final_validate as fv

# The oldest ESPHome release this component is built against (CI pins a
# release of it). Checked at import, before any schema below touches a newer
# API, so an older ESPHome names the cause instead of failing on a missing
# attribute.
MIN_ESPHOME_VERSION = "2026.11.0"


def _release(version):
    v = Version.parse(version)
    return (v.major, v.minor, v.patch)


if _release(ESPHOME_VERSION) < _release(MIN_ESPHOME_VERSION):
    raise ImportError(f"vitohome needs ESPHome {MIN_ESPHOME_VERSION} or newer; this is ESPHome {ESPHOME_VERSION}")

_LOGGER = logging.getLogger(__name__)

# What the firmware reports when the component's folder is not a commit of a
# repository that tracks it.
REVISION_UNKNOWN = "unknown"


def _git(directory: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def component_revision(directory: Path | None = None) -> str:
    """The commit the component is built from: 12 hex digits, with "-dirty"
    when a file of the component differs from it or is not committed.

    ESPHome keeps `.git` in its clone of a git source, and a local source is a
    checkout, so both name their commit. A folder its repository does not
    track (a copy inside another repository) or no git at all: "unknown".
    """
    here = Path(directory) if directory is not None else Path(__file__).resolve().parent
    if _git(here, "ls-files", "--error-unmatch", "--", "__init__.py") is None:
        return REVISION_UNKNOWN
    sha = _git(here, "rev-parse", "--short=12", "HEAD")
    if not sha:
        return REVISION_UNKNOWN
    status = _git(here, "status", "--porcelain", "--", ".")
    return f"{sha}-dirty" if status else sha


CODEOWNERS = ["@SoulSolistice"]
DEPENDENCIES = ["uart"]
# This component ships platform entities (sensor, binary_sensor, ...), but it
# deliberately does NOT AUTO_LOAD their base components. Each
# vito_<platform>.{h,cpp} guards its body with #ifdef USE_<PLATFORM>, and the hub
# guards the few platform-typed members it owns (link binary_sensors, device-id
# and scan-result text_sensors) the same way. A base is therefore pulled in --
# and USE_<PLATFORM> defined -- only when the user actually configures that
# platform via its own `sensor:` / `binary_sensor:` / ... block, so a device
# config compiles just the platforms it uses instead of all ten. Forcing all
# platform bases in via AUTO_LOAD is disallowed by the ESPHome component
# guidelines for exactly this reason.
MULTI_CONF = False

CONF_VITOHOME_ID = "vitohome_id"
CONF_IDENTIFY_DEVICE = "identify_device"
CONF_SETUP_PROBE = "setup_probe"
CONF_ON_FINDER_LINK = "on_finder_link"
CONF_LIST = "list"
CONF_READS = "reads"
CONF_DEVICE = "device"
# Mirrors setup_probe.h: the longest probe read and the most reads in a list.
SETUP_PROBE_MAX_LENGTH = 8
SETUP_PROBE_MAX_READS = 200
# Optional in-component Optolink frame logging (hub-level). See
# vito_uart_interface.h: the adapter already knows where a telegram starts
# and ends, so this needs no `uart: debug:` block and no `after:` delimiter
# rule. The `delimiter: [0x06]` recipe that circulates for Optolink is a P300
# ACK byte and is an ordinary data byte on KW, where it tears frames apart.
CONF_LOG_FRAMES = "log_frames"
# Interactive scan-console lane capacity; see
# VitoHomeComponent::set_raw_queue_capacity for the RAM trade-off. Defaults to
# 0 -- clock sync does not use this lane.
CONF_RAW_QUEUE_SIZE = "raw_queue_size"
CONF_LINK_TIMING = "link_timing"
CONF_ENQ_TO_SEND = "enq_to_send"
CONF_ANSWER_TO_NEXT = "answer_to_next"
CONF_ENQ_TO_SYNC = "enq_to_sync"
CONF_FRAME_TO_ACK = "frame_to_ack"
CONF_ACK_TO_TELEGRAM = "ack_to_telegram"
# The bounds of optolink_types.h (ENQ_TO_SEND_MAX_MS and the others).
ENQ_TO_SEND_MAX_MS = 100
ANSWER_TO_NEXT_MAX_MS = 400
ENQ_TO_SYNC_MAX_MS = 100
FRAME_TO_ACK_MAX_MS = 400
ACK_TO_TELEGRAM_MAX_MS = 100
# Each key's TimingPoint and bound, and the protocols whose link has it.
LINK_TIMING_POINTS = {
    CONF_ENQ_TO_SEND: ("ENQ_TO_SEND", ENQ_TO_SEND_MAX_MS, ("KW", "P300", "GWG")),
    CONF_ANSWER_TO_NEXT: ("ANSWER_TO_NEXT", ANSWER_TO_NEXT_MAX_MS, ("KW", "P300")),
    CONF_ENQ_TO_SYNC: ("ENQ_TO_SYNC", ENQ_TO_SYNC_MAX_MS, ("P300",)),
    CONF_FRAME_TO_ACK: ("FRAME_TO_ACK", FRAME_TO_ACK_MAX_MS, ("P300",)),
    CONF_ACK_TO_TELEGRAM: ("ACK_TO_TELEGRAM", ACK_TO_TELEGRAM_MAX_MS, ("GWG",)),
}
# The recorder (vito_recorder.h): the last bytes and results in RAM, frozen
# after a failure, dumped on demand. Without the block it is not compiled in.
CONF_RECORDER = "recorder"
CONF_SIZE = "size"
CONF_FREEZE_ON = "freeze_on"
CONF_AFTER = "after"
CONF_DUMP_ON_FREEZE = "dump_on_freeze"
CONF_PERSIST = "persist"
# VitoRecorder::MIN_SIZE and MAX_SIZE; 8 bytes an entry.
RECORDER_MIN_SIZE = 32
RECORDER_MAX_SIZE = 4096
RECORDER_SIZE_ESP8266 = 256
RECORDER_SIZE_DEFAULT = 512
# RecorderTrigger; `manual`: only a dump freezes it.
RECORDER_FREEZE = {"timeout": 1, "error": 2, "retry": 4, "manual": 0}
# `persist:` keeps the ring in RTC memory, 8 KB on the ESP32 variants that
# have it and shared with ESPHome's own; ESP8266's 512 bytes hold ESPHome's
# preferences and the boot loader's data.
RECORDER_PERSIST_MAX = 512
RECORDER_PERSIST_NO_RTC = ("ESP32C2", "ESP32C61")


def _target_is_esp8266():
    # No platform outside a build (the unit tests): not ESP8266.
    try:
        return CORE.is_esp8266
    except KeyError:
        return False


def _esp32_variant():
    # None: not an ESP32 build, or no platform at all (the unit tests).
    try:
        if not CORE.is_esp32:
            return None
        from esphome.components.esp32 import get_esp32_variant

        return get_esp32_variant()
    except KeyError:
        return None


def _validate_recorder(config):
    freeze_on = config[CONF_FREEZE_ON]
    if "manual" in freeze_on and len(freeze_on) > 1:
        raise cv.Invalid("'manual' freezes on a dump only and takes no other trigger", path=[CONF_FREEZE_ON])
    if "manual" in freeze_on and config.get(CONF_DUMP_ON_FREEZE):
        raise cv.Invalid(f"'{CONF_DUMP_ON_FREEZE}' needs a trigger in '{CONF_FREEZE_ON}'", path=[CONF_DUMP_ON_FREEZE])
    config = dict(config)
    if CONF_SIZE not in config:
        config[CONF_SIZE] = RECORDER_SIZE_ESP8266 if _target_is_esp8266() else RECORDER_SIZE_DEFAULT
    if CONF_AFTER not in config:
        config[CONF_AFTER] = config[CONF_SIZE] // 4
    if config[CONF_AFTER] >= config[CONF_SIZE]:
        raise cv.Invalid(f"'{CONF_AFTER}' must be less than '{CONF_SIZE}' ({config[CONF_SIZE]})", path=[CONF_AFTER])
    if config[CONF_PERSIST]:
        variant = _esp32_variant()
        if variant is None or variant in RECORDER_PERSIST_NO_RTC:
            raise cv.Invalid(
                f"'{CONF_PERSIST}' needs RTC memory: an ESP32 other than {' and '.join(RECORDER_PERSIST_NO_RTC)}",
                path=[CONF_PERSIST],
            )
        if config[CONF_SIZE] > RECORDER_PERSIST_MAX:
            raise cv.Invalid(f"'{CONF_PERSIST}' holds at most {RECORDER_PERSIST_MAX} entries", path=[CONF_SIZE])
    return config


RECORDER_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.Optional(CONF_SIZE): cv.int_range(min=RECORDER_MIN_SIZE, max=RECORDER_MAX_SIZE),
            cv.Optional(CONF_FREEZE_ON, default=["timeout"]): cv.ensure_list(cv.one_of(*RECORDER_FREEZE, lower=True)),
            cv.Optional(CONF_AFTER): cv.int_range(min=0, max=RECORDER_MAX_SIZE - 1),
            # Each frozen ring to the log at once, then recording again: for
            # an unattended run.
            cv.Optional(CONF_DUMP_ON_FREEZE, default=False): cv.boolean,
            # The ring in RTC memory: kept across a restart but not a power
            # loss, and dumped once a log client connects.
            cv.Optional(CONF_PERSIST, default=False): cv.boolean,
        }
    ),
    _validate_recorder,
)

# The generic raw operation (VitoHomeComponent::queue_raw_op(), raw_op.h): any
# telegram of any layer, for reverse engineering. Off by default; the second
# switch adds the operations that may change the controller (RawClass UNSAFE).
CONF_RAW_ACCESS = "raw_access"
CONF_UNSAFE_RAW_WRITES = "unsafe_raw_writes"
# vitohome.raw_op: one raw operation from a spec line (raw_op.h).
CONF_SPEC = "spec"
RAW_ACCESS_STANDARD = "standard"
RAW_ACCESS_UNRESTRICTED = "unrestricted"

# System-time sync options (hub-level; see VitoHomeComponent::set_time_sync).
CONF_TIME_SYNC = "time_sync"
CONF_CLOCK_ADDRESS = "clock_address"
CONF_DRIFT_THRESHOLD = "drift_threshold"
CONF_SYNC_ON_BOOT = "sync_on_boot"

# Defaults are deliberately conservative: a daily check, a one-minute drift
# tolerance, and a one-shot sync once the time source has first synced (its
# on_time_sync fired -- a merely valid-looking time is not trusted, see
# VitoClock::source_synced_). All three are user-overridable. interval: 0s
# disables the periodic check (boot-only).
CONF_WEEKDAY_BASE = "weekday_base"
WEEKDAY_BASE_AUTO = "auto"
# Values in decode.h's WeekdayBase order (set_clock_weekday_base()).
WEEKDAY_BASES = (WEEKDAY_BASE_AUTO, "sunday_0", "monday_0", "monday_1")

LINK_TIMING_SCHEMA = cv.Schema(
    {
        cv.Optional(key): cv.All(
            cv.positive_time_period_milliseconds,
            cv.Range(max=cv.TimePeriod(milliseconds=bound)),
        )
        for key, (_, bound, _) in LINK_TIMING_POINTS.items()
    }
)

TIME_SYNC_SCHEMA = cv.Schema(
    {
        cv.Optional(CONF_INTERVAL, default="24h"): cv.All(
            cv.positive_time_period_milliseconds, lambda v: _check_interval(v, "time_sync.interval")
        ),
        cv.Optional(CONF_DRIFT_THRESHOLD, default="60s"): cv.positive_time_period_seconds,
        cv.Optional(CONF_SYNC_ON_BOOT, default=True): cv.boolean,
        # How the clock counts its weekday byte. `auto` reads it off the clock:
        # a Sunday read decides, any other day sunday=0 and monday=1..sunday=7
        # look alike, and a sync that writes a Sunday before the clock has
        # shown which writes 0 with a warning (decode.h, WeekdayBase).
        cv.Optional(CONF_WEEKDAY_BASE, default=WEEKDAY_BASE_AUTO): cv.one_of(*WEEKDAY_BASES, lower=True),
        # The device clock datapoint. NOT a constant across Viessmann devices --
        # source-confirmed against the Vitosoft DPDefinitions.xml link tables,
        # which carry three distinct schemes:
        #
        #   NRF_Uhrzeit~0x088E   8-byte DateTimeBCD. The default here, and the
        #                        address openv/vcontrold document for the
        #                        Vitotronic family. Hardware-confirmed on a
        #                        Vitodens 300-W (B3HA).
        #   WPR_Uhrzeit~0x08E0   8-byte DateTimeBCD, but a DIFFERENT address --
        #                        the WPR heat-pump controllers (V200WO1A,
        #                        VBC700_AW, VBC700_BW_WW, VBC702_AW, VBC702_S,
        #                        CU401B_A/G/S). Set clock_address: 0x08E0 there.
        #   GWG_Uhrzeit_*        no BCD blob at all: three separate 1-byte
        #                        registers (0x0074 weekday / 0x0075 hour /
        #                        0x0076 minute). NOT reachable by changing this
        #                        option -- the 8-byte read/write shape is wrong
        #                        for it. _final_validate rejects time sync under
        #                        GWG outright rather than let this look
        #                        configurable when it isn't.
        #
        # Why an option and not a lookup from the device ident: only 16 of the
        # 399 datapoint-type tokens list ANY clock datapoint in the XML, and the
        # Vitodens 300-W token (VScotHO1_72) is NOT one of them even though
        # 0x088E demonstrably works on it. A per-token lookup would therefore
        # answer "unknown" for the overwhelming majority of real devices,
        # including the reference unit. The XML is authoritative that 0x08E0
        # exists and differs; it is not authoritative that 0x088E is right
        # everywhere else.
        #
        # 8 bytes of BCD is assumed regardless (VitoClock::CLOCK_LEN): both
        # DateTimeBCD variants are 8 bytes, only the address moves.
        cv.Optional(CONF_CLOCK_ADDRESS, default=0x088E): cv.hex_uint16_t,
    }
)

# Shared platform option names. Centralised here (rather than redefined in each
# platform file) so a single string change propagates to every consumer -- the
# same reason ESPHome core hoists shared CONF_ keys into components/const. The
# per-platform validation of these keys (e.g. the byte_length int_range, which
# differs 1..4 vs 1..2 by platform) stays in each platform's schema; only the
# option *name* is shared.
#
# CONF_LENGTH and CONF_PROTOCOL are NOT defined here: they already exist in
# esphome.const with identical values, so they are imported above and re-exported
# through this module like the rest. Defining a second literal for a key ESPHome
# core already owns is how the two drift apart. Everything below is genuinely
# component-specific and has no upstream counterpart.
CONF_CONVERTER = "converter"
CONF_SIGNED = "signed"
CONF_READ_BACK = "read_back"
CONF_STATE_ADDRESS = "state_address"
CONF_BYTE_OFFSET = "byte_offset"
CONF_BYTE_LENGTH = "byte_length"
# A run of adjacent bits inside one byte, named by its mask (0xF0 = high
# nibble, 0x08 = one flag). Shared by every platform: binary_sensor has always
# taken it ("any masked bit set"); sensor, text_sensor enum, number, select and
# switch take it as a FIELD (decode.h, "bit fields"), and on the three writable
# platforms a write becomes a read-modify-write of that byte (vitohome.h,
# rmw_pending_). A mask rather than a bit position because a mask has no
# numbering convention -- see docs/design_notes.md SS8e.
CONF_BIT_MASK = "bit_mask"
# A sensor value kept in several cells, most significant first, each with a
# factor: 100 x hundreds + units (sensor.py, parts_read.h).
CONF_PARTS = "parts"
CONF_FACTOR = "factor"
# GWG access mode (2026-08-24). Only meaningful under `protocol: GWG` --
# enforced in _final_validate below, the same place the single-byte GWG
# address constraint already lives, since both need the full config visible
# to know the hub's protocol.
#
# Wired into every addressed platform (_ACCESS_DOMAINS). A GWG datapoint's
# access mode selects the TYPE byte, and GWG addresses are per-mode, so
# `address:` alone is ambiguous -- Vitosoft's own GWG tables have five
# different datapoints at address 0x01 across four modes.
#
# ONE mode drives both directions. Vitosoft pairs every writable GWG datapoint
# as (EEPROM_READ, EEPROM_WRITE) or (BE_READ, BE_WRITE), never across modes, so
# a separate write_access would be a way to express only wrong things. The two
# KMBUS modes have no write TYPE byte at all; the engine refuses a write in
# those rather than silently substituting another mode.
CONF_ACCESS = "access"

# Platforms whose schema accepts `access:`. Kept here so _final_validate and
# the platform modules cannot drift apart.
_ACCESS_DOMAINS = ("sensor", "binary_sensor", "text_sensor", "number", "select", "switch", "text", "climate")

# The subset of those that WRITE. The GWG link permanently refuses a write in
# an access mode with no write telegram type, and the write lane's response to a
# permanent refusal is to drop the item and log -- so such an entity would
# compile, publish, accept a value from Home Assistant, and silently never
# write it. Rejected at config time instead (see _final_validate).
_WRITE_DOMAINS = ("number", "select", "switch", "text", "climate")

# Access modes with no write telegram type in the openv wiki's Protokoll-GWG
# table -- mirrors gwgWriteTypeByte()/gwgModeIsWritable() in optolink_codec_gwg.h, which
# return kNoGwgWriteType for exactly these two.
_READ_ONLY_ACCESS_MODES = ("kmbus_ram", "kmbus_eeprom")

vitohome_ns = cg.esphome_ns.namespace("vitohome")
optolink_ns = vitohome_ns.namespace("optolink")

# GWG access mode (2026-08-24). Mirrors optolink_codec_gwg.h::GWGAccessMode
# exactly -- name, order and member spelling all have to match by hand since
# this is a Python-side reference to a C++ enum class, not a generated
# binding; a mismatch here fails at C++ compile time (unknown enumerator),
# not at `esphome config` time. See optolink_codec_gwg.h for the evidence behind each
# mode's TYPE byte (openv wiki, Protokoll-GWG).
GWGAccessMode = optolink_ns.enum("GWGAccessMode", is_class=True)
GWG_ACCESS_MODES = {
    "physical": GWGAccessMode.PHYSICAL,
    "virtual": GWGAccessMode.VIRTUAL,
    "eeprom": GWGAccessMode.EEPROM,
    "xram": GWGAccessMode.XRAM,
    "port": GWGAccessMode.PORT,
    "be": GWGAccessMode.BE,
    "kmbus_ram": GWGAccessMode.KMBUS_RAM,
    "kmbus_eeprom": GWGAccessMode.KMBUS_EEPROM,
}

# `access: rpc` (P300 only). The datapoint is read as a remote procedure call
# -- function code 0x07 -- instead of a Virtual_READ. Vitosoft marks such
# datapoints FCRead Remote_Procedure_Call. Some are called with a parameter,
# `prefix:` here and PrefixRead there: typically the index of one entry in a
# list the controller keeps behind a single address (the LON participant list
# at 0xA010, one entry per index), so several entities share an address and
# differ only in their prefix. Others take none (the boiler-sequence values of a
# cascade controller), and then `prefix:` is simply left out. `length:` and
# `byte_offset:` mean what they mean for a read of the same datapoint -- the
# bytes decoded, from the start of the answer or from inside it -- but they do
# not go on the wire: the request carries the prefix's length, and the
# controller answers with the whole entry (the catalog's BlockLength).
#
# Read-only platforms only (_RPC_DOMAINS). Vitosoft also marks procedures
# Remote_Procedure_Call -- reset a circuit's parameters, clear the fault
# history -- and those are calls with an effect, not readings, so polling one
# would run it every cycle. Nothing on the wire tells the two apart; the
# catalog does (scripts/gen_catalog.py emits readings only), so `access: rpc`
# is for an address the catalog calls a reading. A procedure is a `button` of
# `type: action` (button.py), which runs it once per press, or a raw-lane call
# (queue_raw_rpc). KW and GWG have no such telegram; _final_validate rejects
# `access: rpc` under both.
ACCESS_RPC = "rpc"
CONF_PREFIX = "prefix"
# Equal to VitoEntityBase::RPC_PREFIX_MAX (vito_entity.h; test_limits_agree.py).
# Vitosoft's longest PrefixRead is three bytes.
RPC_PREFIX_MAX = 4
_RPC_DOMAINS = ("sensor", "binary_sensor", "text_sensor")
# Where _final_validate looks for `access: rpc`: the readings above, and the
# action button (button.py, `type: action`), which runs a procedure.
_RPC_CHECK_DOMAINS = (*_RPC_DOMAINS, "button")

# `access: gfa` (KW and P300). The datapoint lives in the burner control
# (Gasfeuerungsautomat, GFA), a second controller behind the Vitotronic, and is
# read in ITS address space: the KW telegram 0x6B instead of the read's 0xF7.
# Under P300 the engine drops the link to KW for it and re-establishes P300
# afterwards, since a P300 controller refuses 0x6B as a function code
# (optolink_p300.h); that detour costs up to two ENQ waits (about 2 s
# each) per run of GFA reads. Vitosoft marks such
# datapoints FCRead GFA_READ -- the burner control's P-parameters at 0x4000 + n
# (fan speed, ionisation current, burner phase, ...) and its coding parameters
# from 0x0000 -- and the same address in the Vitotronic's own space is a
# different datapoint (0x4050 reads FF there, the chip byte here). `length:`,
# `byte_offset:` and the converters mean what they mean for any read.
#
# Read-only platforms only (_GFA_DOMAINS): Vitosoft defines no GFA write at all.
# Hardware-confirmed on VScotHO1_72 (burner control 0x24), over KW and over the
# P300 detour. GWG has no such telegram; _final_validate rejects `access: gfa`
# there.
ACCESS_GFA = "gfa"
_GFA_DOMAINS = _RPC_DOMAINS
_GFA_PROTOCOLS = ("KW", "P300")


@dataclass(frozen=True)
class AccessSpace:
    """One `access:` value: where a datapoint lives, which protocols have a
    telegram for it (PROTOCOLS values), whether it is written, and how a config
    that uses it under another protocol is refused (it completes "... but
    protocol 'X' ", and may name it as {protocol})."""

    protocols: tuple[str, ...]
    writable: bool
    refusal: str


# Every `access:` value, mirroring AddressSpace (address_space.h, where the hub
# turns it into a telegram). _validate_access_spaces() checks every entity
# against this table; a new access function is a row here, its enumerator and
# telegram on the C++ side, and its codegen in emit_access().
ACCESS_SPACES = {
    ACCESS_RPC: AccessSpace(
        ("P300",),
        False,
        "has no remote procedure call telegram -- it is function code 0x07 of P300 (VS2) only. Remove it, or "
        "read the datapoint another way.",
    ),
    ACCESS_GFA: AccessSpace(
        _GFA_PROTOCOLS,
        False,
        "has no GFA read telegram -- the burner control is read with the KW telegram 0x6B, on KW (VS1) and, "
        "through KW, P300 (VS2) only. Remove it, or set the protocol the unit speaks.",
    ),
    **{
        mode: AccessSpace(
            ("GWG",),
            mode not in _READ_ONLY_ACCESS_MODES,
            "has no such access mode: it selects a GWG TYPE byte and has no effect under protocol '{protocol}'. "
            "Remove it or set protocol: GWG on the vitohome hub.",
        )
        for mode in GWG_ACCESS_MODES
    },
}


def read_access(value):
    """`access:` on a read-only platform: a GWG access mode, `rpc` or `gfa`."""
    if isinstance(value, str) and value.strip().lower() in (ACCESS_RPC, ACCESS_GFA):
        return value.strip().lower()
    try:
        return cv.enum(GWG_ACCESS_MODES, lower=True)(value)
    except cv.Invalid as err:
        raise cv.Invalid(f"{err.msg}, or '{ACCESS_RPC}' or '{ACCESS_GFA}'") from err


RPC_PREFIX_SCHEMA = cv.All(cv.ensure_list(cv.hex_uint8_t), cv.Length(min=1, max=RPC_PREFIX_MAX))


def emit_access(var, config):
    """Emit `access:` -- a GWG mode, an `access: rpc` read and its prefix, or an `access: gfa` read."""
    access = config.get(CONF_ACCESS)
    if access is None:
        return
    if str(access) == ACCESS_RPC:
        # An empty prefix still marks the entity an RPC: a call without a parameter.
        cg.add(var.set_rpc_prefix(config.get(CONF_PREFIX, [])))
    elif str(access) == ACCESS_GFA:
        cg.add(var.set_gfa())
    else:
        cg.add(var.set_access(access))


# One {wire value -> label} row of a lookup table (vito_entity.h). Emitted as a
# `static const VitoOption name[] = {...}` array; see emit_option_table.
VitoOption = vitohome_ns.struct("VitoOption")

# One Betriebsart preset row (vito_climate.h). Emitted as a
# `static const VitoClimatePreset name[] = {...}` array; see
# climate.py::_emit_preset_table.
VitoClimatePreset = vitohome_ns.struct("VitoClimatePreset")

# One read of a setup probe list (setup_probe.h).
SetupProbeRead = vitohome_ns.struct("SetupProbeRead")

VitoHomeComponent = vitohome_ns.class_("VitoHomeComponent", cg.PollingComponent, uart.UARTDevice)

# vitohome.raw_op: queue_raw_op() from an automation, the spec a constant or a
# lambda. The hub's raw_access / unsafe_raw_writes decide at run time, as for
# a lambda's call.
automation.register_apply_action(
    "vitohome.raw_op",
    cv.Schema(
        {
            cv.GenerateID(): cv.use_id(VitoHomeComponent),
            cv.Required(CONF_SPEC): cv.templatable(cv.string_strict),
        }
    ),
    automation.ApplyField(CONF_SPEC, "queue_raw_op", cg.std_string),
)

# Selectable protocols. P300 (VS2) and KW (VS1) are confirmed on hardware. GWG
# builds through the same engine template; its reads are confirmed, of its
# writes only EEPROM writes, and selecting it says so at compile time. The value
# is the build-flag token (P300/KW/GWG) that selects the engine via
# protocol_select.h.
PROTOCOLS = {
    "P300": "P300",
    "VS2": "P300",
    "KW": "KW",
    "VS1": "KW",
    "GWG": "GWG",
}


@dataclass(frozen=True)
class Converter:
    """A named decode/encode preset.

    ``scale`` is the multiplier applied to the raw integer (raw * scale = value);
    ``default_signed`` is whether the raw integer is interpreted as two's
    complement when no explicit ``signed:`` is given; ``lengths`` is the set of
    payload byte-lengths that make physical sense for the preset; ``encodable``
    marks presets usable on a write path (``number`` / ``select``).

    Sign defaults follow the Viessmann Vitosoft conversions verified against
    VitoWiFi at the pinned commit: ``Div2`` and ``Div10`` are signed (so a
    sub-zero temperature decodes correctly), everything else is unsigned.

    Note: because the component decodes the payload itself, these length sets are about what is *physically sensible and float32-safe
    after scaling*, not about VitoWiFi's internal asserts. The values that are
    still load-bearing are the per-``number`` encodable-range checks in
    ``number.py`` (a raw value that does not fit the byte width is rejected at
    ``esphome config`` time).
    """

    scale: float
    default_signed: bool
    lengths: tuple
    encodable: bool
    # RotateBytes: the same bytes assembled big-endian (read_be in decode.h).
    big_endian: bool = False


CONVERTERS = {
    # name           scale         signed  lengths        encodable
    "noconv": Converter(1.0, False, (1, 2, 3, 4), True),
    "div2": Converter(0.5, True, (1, 2), True),
    "div10": Converter(0.1, True, (1, 2), True),
    "div100": Converter(0.01, False, (1, 2, 4), True),
    "div1000": Converter(0.001, False, (2, 4), True),
    # Sec2Hour (value / 3600). Read-only: nobody writes an hours counter, and
    # the seconds value of a 4-byte counter exceeds float32's exact range
    # (which is exactly why decode happens in double here, not float32).
    "sec2hour": Converter(1.0 / 3600.0, False, (4,), False),
    "mult2": Converter(2.0, False, (1, 2, 4), True),
    "mult5": Converter(5.0, False, (1, 2, 4), True),
    "mult10": Converter(10.0, False, (1, 2, 4), True),
    "mult100": Converter(100.0, False, (1, 2, 4), True),
    # RotateBytes: big-endian 2-byte coding values (GWG_Codierstecker_Kennziffer,
    # VSKO_Scot_NEC_*). Read-only; decoded via decode_scaled_be.
    "rotatebytes": Converter(1.0, False, (2,), False, big_endian=True),
}


def converter_scale(name: str) -> float:
    return CONVERTERS[name].scale


def scale_literal(name_or_scale: str | float) -> cg.RawExpression:
    """The converter scale as a C++ *double* literal expression.

    Passing the Python float straight into codegen makes ESPHome emit a float32
    literal (``set_scale(0.1f)``), quantizing the scale constant *before* the
    decode path's double multiply -- for div10/div100/div1000/sec2hour a large
    share of raw values then publish a float32 one ULP off the correctly-rounded
    value, silently narrowing the "read in uint64, scale in double, narrow last"
    guarantee. ``repr()`` of a Python float is the shortest decimal that
    round-trips, and C++ parses an unsuffixed literal as double, so the C++
    constant is bit-identical to the Python double. Takes a converter name or
    a scale value.
    """
    scale = CONVERTERS[name_or_scale].scale if isinstance(name_or_scale, str) else name_or_scale
    return cg.RawExpression(repr(float(scale)))


def llround(x: float) -> int:
    """Round half away from zero -- the exact semantics of C++ ``std::llround``.

    Python's built-in ``round()`` is banker's rounding (half to even), which
    diverges from ``decode.h::encode_scaled`` at negative half-steps: e.g.
    ``round(-128.5) == -128`` (fits int8) while ``llround(-128.5) == -129``
    (rejected at runtime). Any config-time check that claims to mirror the C++
    encode path must use this, not ``round()``.
    """
    return int(math.floor(abs(x) + 0.5)) * (1 if x >= 0 else -1)


def converter_big_endian(name: str) -> bool:
    return CONVERTERS[name].big_endian


def converter_default_signed(name: str) -> bool:
    return CONVERTERS[name].default_signed


# Widest BLOCK READ this component will issue in one telegram.
#
# EVIDENCE. A 42-byte read succeeds on P300 (VScotHO1_72, 2026-07-10):
#     >>> 41:05:00:01:73:60:2A:03                (read 0x7360, 0x2A = 42 bytes)
#     <<< 06:41:2F:01:01:73:60:2A:<42 bytes>:2B  (MessageIdentifier 0x01)
# 22 and 32 were proven the same day. Nothing wider has been tried.
#
# THE OLD VALUE, 37, WAS FICTION. It was introduced here as "the widely-cited
# safe maximum" with no citation, and nothing supports it:
#   * openv's Protokoll 300 spec documents the length byte as the count of bytes
#     between 0x41 and the checksum, and names NO maximum read length.
#     https://github.com/openv/openv/wiki/Protokoll-300
#   * vcontrold defines no read wider than 9 bytes -- its own documented
#     limitation, not the protocol's.
#     https://github.com/openv/openv/wiki/vcontrold.xml
#   * The one hardware observation ever cited for it -- a 40-byte read at 0x7362
#     erroring on P300 -- was a misdiagnosis. 0x7362 is not a datapoint; it is
#     the block base 0x7360 plus BytePosition 2, an address this generator
#     fabricated. A 2-byte read there fails identically.
# Where 37 probably came from: the response to a 32-byte read opens `41:25:...`,
# and 0x25 = 37, because the P300 length byte counts 5 + payload. Someone read a
# telegram length byte as a data length. Speculative, but it is the only account
# of the number that fits an observed frame.
#
# 48 is chosen as the ceiling we are willing to ATTEMPT: it covers every block
# the catalogs emit (the widest is the 42-byte Beschriftung_* label block, which
# is proven), and it equals VitoHomeComponent::RAW_READ_MAX (test_limits_agree.py)
# so the raw scan console can test any block read before you enable the entity
# that performs it.
# Bytes 43..48 are unverified. Raise it with evidence, not lore.
MAX_P300_READ_LENGTH = 48

# A text entity's datapoint: one day's switching-time program, four ON/OFF
# pairs. Read and written whole (text.py).
SCHALTZEITEN_LENGTH = 8

# Largest block a whole-block read-modify-write sends; equal to
# VitoHomeComponent::MAX_RMW_BLOCK (vitohome.h; test_limits_agree.py). The
# device writes its whole datapoint, so a field smaller than its block is
# written by reading the block, replacing the field and writing all of it back
# (docs/design_notes.md SS5b).
# Hardware-proven P300 write sizes are 1, 2 and 8 bytes; 16 covers every writable
# block in the Vitosoft export apart from the 42-byte label strings.
MAX_RMW_BLOCK = 16


def validate_length_in(min_len: int, max_len: int):
    """Return a validator accepting an integer byte-length in [min_len, max_len]."""

    def validate(value):
        value = cv.positive_int(value)
        if not (min_len <= value <= max_len):
            raise cv.Invalid(f"length must be between {min_len} and {max_len} bytes (got {value})")
        return value

    return validate


def field_width(config) -> int:
    """The wire value width: ``byte_length`` under extraction, else ``length``.

    Shared by number/select/switch, which previously each carried a private
    ``_field_width`` with an identical body.
    """
    if CONF_BYTE_OFFSET in config:
        return config.get(CONF_BYTE_LENGTH, 1)
    return config[CONF_LENGTH]


def validate_block_extraction(plain_lengths: tuple):
    """Return the shared ``length`` / ``byte_offset`` / ``byte_length`` validator.

    number.py, select.py and switch.py all support a field inside a block with
    byte-identical rules; only the set of widths allowed WITHOUT ``byte_offset``
    differs (number accepts 1..4, select/switch 1..2), which is what
    ``plain_lengths`` parameterises. With ``byte_offset`` the field is
    ``byte_length`` (default 1) bytes at ``byte_offset`` of a ``length``-byte
    block, in one of two shapes:

    * **Block mode** (no ``state_address``): ``address`` is the block base, read
      AND written there. A write reads the block, replaces the field and writes
      the whole block back -- the device writes its whole datapoint, so anything
      narrower overwrites the rest of the block with telegram bytes
      (hardware-confirmed, docs/design_notes.md SS5b). ``length`` is capped at
      MAX_RMW_BLOCK.
    * **Interior shape** (with ``state_address``, the original form): the block
      is read at ``state_address`` and the field written to its own interior
      register at ``address``. Kept so existing configs validate, but it WARNS:
      an interior address need not exist (0x7362, SS8g), and where one is
      declared it is generally another datapoint.
    """

    def validate(config):
        length = config[CONF_LENGTH]
        if CONF_BYTE_OFFSET in config:
            if not 1 <= length <= MAX_P300_READ_LENGTH:
                raise cv.Invalid(
                    f"with byte_offset, length is a block read and must be 1..{MAX_P300_READ_LENGTH} (got {length})",
                    path=[CONF_LENGTH],
                )
            if CONF_STATE_ADDRESS not in config and length > MAX_RMW_BLOCK:
                raise cv.Invalid(
                    f"block mode (byte_offset without state_address) writes the whole block, which must be "
                    f"1..{MAX_RMW_BLOCK} bytes (got {length})",
                    path=[CONF_LENGTH],
                )
            if CONF_STATE_ADDRESS in config:
                _LOGGER.warning(
                    "'%s': byte_offset with state_address writes the field to its own interior address 0x%04X. "
                    "That address need not exist, and where one is declared it is generally another datapoint; "
                    "the device also writes its whole datapoint, so a narrower write corrupts the rest of it. "
                    "Prefer block mode: drop state_address and set address to the block base -- the whole block "
                    "is then read, the field replaced and the block written back (docs/converters.md).",
                    config.get(CONF_NAME, "?"),
                    config[CONF_ADDRESS],
                )
            width = config.get(CONF_BYTE_LENGTH, 1)
            if config[CONF_BYTE_OFFSET] + width > length:
                raise cv.Invalid(
                    f"byte_offset ({config[CONF_BYTE_OFFSET]}) + byte_length ({width}) must be <= length ({length})",
                    path=[CONF_BYTE_OFFSET],
                )
        else:
            if CONF_BYTE_LENGTH in config:
                raise cv.Invalid("byte_length requires byte_offset", path=[CONF_BYTE_LENGTH])
            if length not in plain_lengths:
                allowed = " or ".join(str(x) for x in plain_lengths)
                if len(plain_lengths) > 2:
                    raise cv.Invalid(f"length must be between 1 and 4 bytes (got {length})", path=[CONF_LENGTH])
                raise cv.Invalid(f"length must be {allowed} bytes (got {length})", path=[CONF_LENGTH])
        return config

    return validate


def _contiguous_bit_mask(value):
    """A field mask must be one run of adjacent set bits (0x0C, 0xF0; not 0x0A).

    Mirrors ``decode.h::bit_mask_contiguous``. A gapped mask has no single
    field value -- there is no shift that turns it into a number -- so it is
    rejected here rather than decoded into something plausible.
    """
    if value == 0:
        raise cv.Invalid("bit_mask must select at least one bit")
    low = value & -value
    if (value + low) & value:
        raise cv.Invalid(
            f"bit_mask 0x{value:02X} is not contiguous: a field is one run of adjacent bits "
            "(e.g. 0x0C or 0xF0); a gapped mask has no single field value"
        )
    return value


# The FIELD-mask spelling (sensor / text_sensor enum / number / select / switch).
# binary_sensor keeps plain hex_uint8_t: its "any masked bit set" semantics are
# well defined for any mask.
BIT_MASK_SCHEMA = cv.All(cv.hex_uint8_t, _contiguous_bit_mask)


def bit_field_max(mask: int) -> int:
    """Largest value a field under ``mask`` can hold (0x0F for 0xF0, 1 for 0x08).

    Mirrors ``decode.h::bit_field_max``; every config-time value check against a
    bit field goes through this.
    """
    return mask >> ((mask & -mask).bit_length() - 1)


def validate_bit_field(*, writable: bool):
    """Return the shared ``bit_mask`` shape validator.

    Every bit field lives in ONE byte (none of the 238 in the Vitosoft export
    spans two), so the field width must be 1: ``length: 1``, or ``byte_length: 1``
    with ``byte_offset``. A ``signed`` field is rejected: the export has no
    signed bit field to test one against, and the runtime decodes fields
    unsigned.

    On a writable platform the write is a read-modify-write of one register --
    the byte is read at ``address`` and written back there -- so the read and
    the write must be the same register: no ``state_address`` and no
    ``byte_offset`` (whose write target would be an interior address that no
    datapoint declares; docs/design_notes.md SS8g).
    """

    def validate(config):
        if CONF_BIT_MASK not in config:
            return config
        width = config.get(CONF_BYTE_LENGTH, 1) if CONF_BYTE_OFFSET in config else config[CONF_LENGTH]
        if width != 1:
            raise cv.Invalid(
                f"bit_mask selects bits of ONE byte, so the field must be 1 byte wide "
                f"(length: 1, or byte_length: 1 with byte_offset; got {width})",
                path=[CONF_BIT_MASK],
            )
        if config.get(CONF_SIGNED):
            raise cv.Invalid(
                "signed cannot be combined with bit_mask: bit fields are decoded unsigned",
                path=[CONF_SIGNED],
            )
        if writable and CONF_STATE_ADDRESS in config:
            # A read-modify-write reads and writes ONE register: the byte (or,
            # with byte_offset, the whole block) at `address`.
            raise cv.Invalid(
                "a bit_mask write is a read-modify-write of one register (read at address and written back "
                "there), so state_address cannot be used with bit_mask; for a field inside a block use "
                "byte_offset with address = the block base",
                path=[CONF_STATE_ADDRESS],
            )
        return config

    return validate


def validate_bit_field_values(config, values, key):
    """Reject a raw value that cannot fit the ``bit_mask`` field.

    Shared by select (options), switch (on/off values) and text_sensor enum
    (options). Mirrors the runtime refusal in decode.h::merge_bit_field: an
    over-wide value is never truncated into the field.
    """
    if CONF_BIT_MASK not in config:
        return config
    mask = config[CONF_BIT_MASK]
    top = bit_field_max(mask)
    for value in values:
        if not 0 <= value <= top:
            raise cv.Invalid(
                f"value {value} does not fit bit_mask 0x{mask:02X} (field values 0..{top})",
                path=[key],
            )
    return config


def emit_bit_mask(var, config):
    """Emit ``set_field_mask()`` when ``bit_mask`` is configured."""
    if CONF_BIT_MASK in config:
        cg.add(var.set_field_mask(config[CONF_BIT_MASK]))


def validate_fault_codes(config, key):
    """Reject fault-code map keys that cannot fit the one-byte wire code.

    Shared by ``text_sensor`` (``type: error_history``) and ``event``: both map
    the decoded code BYTE to a label, so a wider key is a dead entry that can
    never match. Applied as a POST-validator, because a voluptuous key-marker
    that raises is swallowed into a generic 'extra keys' error -- the range check
    has to run after key parsing.
    """
    for code in config.get(key, {}):
        if not 0 <= code <= 0xFF:
            raise cv.Invalid(f"fault code 0x{code:X} does not fit one byte (0..0xFF)", path=[key])
    return config


def pop_poll_interval(config):
    """Remove and return the per-datapoint ``update_interval``, in milliseconds.

    MUST be called before ``cg.register_component``: ``update_interval`` is a
    reserved ESPHome key, and register_component would emit
    ``set_update_interval()`` -- a PollingComponent method these passive entities
    do not have. The hub drives polling; this is kept only as a per-datapoint
    poll interval, applied via :func:`emit_poll_interval`.
    """
    interval = config.pop(CONF_UPDATE_INTERVAL, None)
    return None if interval is None else int(interval.total_milliseconds)


def emit_poll_interval(var, poll_ms):
    """Emit ``set_poll_interval()`` when a per-datapoint interval was given.

    The hub schedules at hub-tick granularity and warns at runtime if this is
    shorter than the hub's own interval.
    """
    if poll_ms is not None:
        cg.add(var.set_poll_interval(poll_ms))


# --- hub-fed sensor tables (M4) ---------------------------------------------
#
# The hub's connectivity binary_sensors and its device_id / scan_result
# text_sensors are configured in their own platform blocks, so no single to_code
# ever sees the full set. Each platform therefore *collects* its entity here and
# a FINAL-priority step below emits one static table per kind and hands the hub
# a pointer and a count -- replacing three std::vectors that grew by push_back.
#
# The collection lives in CORE.data (not a module global) because CORE.reset()
# clears it: a module global would leak entities between configs compiled in one
# process, which is exactly what the test suite does.
#
# Single-hub assumption: the store is keyed only by sensor KIND, and a single
# _HUB_VAR records the one hub, so every collected sensor is attributed to it.
# This holds because MULTI_CONF is False -- exactly one `vitohome:` instance is
# permitted, hence one possible parent. If MULTI_CONF were ever set True (e.g.
# two Optolink buses on one node), this would misattribute every sensor to the
# last hub; the fix is to key the store by the resolved parent and emit one
# table per (hub, kind). The platform files still resolve CONF_VITOHOME_ID, so
# the parent handle is available to reintroduce.
_HUB_SENSORS = "hub_sensors"
_HUB_VAR = "hub_var"
HUB_LINK_SENSORS = "link"
HUB_DEVICE_ID_SENSORS = "device_id"
HUB_RAW_RESULT_SENSORS = "raw_result"


def register_hub_sensor(kind, var):
    """Collect a hub-fed sensor for the FINAL table emission."""
    store = CORE.data.setdefault("vitohome", {}).setdefault(_HUB_SENSORS, {})
    store.setdefault(kind, []).append(var)


def _emit_hub_sensor_table(hub, kind, sensors, cpp_type, setter):
    """Emit one `static T *const <hub>_<kind>_sensors[]` table and hand it to the hub.

    Deliberately NOT cg.static_const_array(): that renders `static const T name[]`,
    which for a pointer element type binds the const to the POINTEE
    (`const T *`). These sensors are published to, so the array must be
    `T *const` -- const pointers to non-const sensors -- to match the hub's
    `T *const *` member. Either way no heap is involved, which is the point.
    """
    if not sensors:
        return
    name = f"{hub}_{kind}_sensors"
    items = ", ".join(str(sensor) for sensor in sensors)
    cg.add(cg.RawStatement(f"static {cpp_type} *const {name}[] = {{{items}}};"))
    cg.add(getattr(hub, setter)(cg.RawExpression(name), len(sensors)))


@coroutine_with_priority(CoroPriority.FINAL)
async def _emit_hub_sensor_tables():
    """Emit the three hub-fed sensor tables once every platform has registered.

    Runs at FINAL priority so every entity variable is already declared by the
    time the table initializers reference them.
    """
    data = CORE.data.get("vitohome", {})
    hub = data.get(_HUB_VAR)
    store = data.get(_HUB_SENSORS, {})
    if hub is None or not store:
        return
    _emit_hub_sensor_table(
        hub, HUB_LINK_SENSORS, store.get(HUB_LINK_SENSORS), "binary_sensor::BinarySensor", "set_link_sensors"
    )
    _emit_hub_sensor_table(
        hub,
        HUB_DEVICE_ID_SENSORS,
        store.get(HUB_DEVICE_ID_SENSORS),
        "text_sensor::TextSensor",
        "set_device_id_sensors",
    )
    _emit_hub_sensor_table(
        hub,
        HUB_RAW_RESULT_SENSORS,
        store.get(HUB_RAW_RESULT_SENSORS),
        "text_sensor::TextSensor",
        "set_raw_result_sensors",
    )


# CORE.data["vitohome"] key: rows -> the emitted VitoOption array (emit_option_table).
_OPTION_TABLES = "option_tables"


def emit_option_table(config, mapping, suffix):
    """Emit ``static const VitoOption <id>_<suffix>[] = {...}`` and return (array, count).

    Replaces a run of one ``add_option()`` / ``add_code()`` statement per row.
    Each of those did an ``emplace_back`` on a growing ``std::vector``, so a
    94-entry fault map reallocated eight times (capacity 1 -> 128) and freed each
    predecessor, interleaved with every other allocation ESPHome makes during
    setup(). Over the complete catalog that is 1883 rows and 662 boot
    allocations -- absorbed on an ESP32, disqualifying on an ESP8266 (~40 KiB
    heap, umm_malloc, no MMU).

    The table lands in .rodata and the entity keeps only a pointer and a count,
    so the runtime cost is zero heap. Labels are escaped with
    :func:`cpp_string_literal` exactly as ``datapoint_expression`` does.

    Identical tables are emitted ONCE and shared. A catalog repeats one map on
    many entities -- the ten system fault-history slots carry the same codes,
    and a GFA companion (example/catalogs/<lang>/gfa/) gives the same chip map to
    all twenty burner-control slots -- and each copy cost 8 bytes per row of
    .rodata (the label strings were already merged by the compiler). The cache
    is keyed by the rows themselves and lives in CORE.data (guideline D1).

    Returns ``(None, 0)`` for an empty mapping: a zero-length array is not valid
    C++, and the entity's null/0 defaults already mean "no table".
    """
    if not mapping:
        return None, 0
    rows = tuple(f"{{{int(value)}, {cpp_string_literal(label)}}}" for value, label in mapping.items())
    cache = CORE.data.setdefault("vitohome", {}).setdefault(_OPTION_TABLES, {})
    if rows not in cache:
        table_id = ID(f"{config[CONF_ID]}_{suffix}", is_declaration=True, type=VitoOption)
        initializer = cg.ArrayInitializer(*[cg.RawExpression(r) for r in rows], multiline=True)
        cache[rows] = cg.static_const_array(table_id, initializer)
    return cache[rows], len(rows)


def emit_uint32_table(config, values, suffix):
    """Emit ``static const uint32_t <id>_<suffix>[] = {...}`` and return (array, count).

    The plain-value counterpart of :func:`emit_option_table`, for select's
    option values and switch's on-state values. Same rationale, same empty-input
    contract.
    """
    values = list(values)
    if not values:
        return None, 0
    table_id = ID(f"{config[CONF_ID]}_{suffix}", is_declaration=True, type=cg.uint32)
    return cg.static_const_array(table_id, cg.ArrayInitializer(*[int(v) for v in values])), len(values)


def emit_write_target(var, config, read_addr, write_addr):
    """Emit the write datapoint and any block-extraction setters.

    Shared by number/select/switch, whose to_code() bodies carried three
    byte-identical copies of this block.

    Block mode (``byte_offset`` without ``state_address``): the read datapoint IS
    the write datapoint (the whole block at the base), so none is emitted; the
    field geometry goes to set_block_field(), which makes the hub write a
    whole-block read-modify-write. Interior shape (with ``state_address``): the
    state read is ``length`` bytes at the state address while the WRITE datapoint
    carries only the FIELD width at the field's own register. Without extraction
    a write datapoint is emitted only when the read and write addresses differ.
    """
    if CONF_BYTE_OFFSET in config and CONF_STATE_ADDRESS not in config:
        width = config.get(CONF_BYTE_LENGTH, 1)
        cg.add(var.set_extract_byte(config[CONF_BYTE_OFFSET]))
        if CONF_BYTE_LENGTH in config:
            cg.add(var.set_extract_len(config[CONF_BYTE_LENGTH]))
        cg.add(var.set_block_field(config[CONF_BYTE_OFFSET], width))
    elif CONF_BYTE_OFFSET in config:
        width = config.get(CONF_BYTE_LENGTH, 1)
        cg.add(var.set_write_datapoint(datapoint_expression(config[CONF_NAME], write_addr, width)))
        cg.add(var.set_extract_byte(config[CONF_BYTE_OFFSET]))
        if CONF_BYTE_LENGTH in config:
            cg.add(var.set_extract_len(config[CONF_BYTE_LENGTH]))
    elif read_addr != write_addr:
        cg.add(var.set_write_datapoint(datapoint_expression(config[CONF_NAME], write_addr, config[CONF_LENGTH])))


def validate_converter_length(config):
    """Cross-check ``length`` against the converter's sensible length set.

    Surfaces at ``esphome config`` time rather than as a wrong decode at
    runtime.
    """
    name = config[CONF_CONVERTER]
    allowed = CONVERTERS[name].lengths
    if config[CONF_LENGTH] not in allowed:
        allowed_str = ", ".join(str(x) for x in allowed)
        raise cv.Invalid(
            f"converter '{name}' supports length {allowed_str} (got {config[CONF_LENGTH]})",
            path=[CONF_LENGTH],
        )
    return config


def resolve_signed(config) -> bool:
    """The explicit ``signed:`` if present, else the converter's default."""
    if config.get(CONF_SIGNED) is not None:
        return config[CONF_SIGNED]
    return CONVERTERS[config[CONF_CONVERTER]].default_signed


def raw_fits(raw_value: int, length: int, is_signed: bool) -> bool:
    """Whether ``raw_value`` fits ``length`` bytes (signed or unsigned).

    Mirrors the range check in ``decode.h::encode_scaled`` exactly, so the
    Python config-time check and the C++ runtime guard agree.
    """
    if is_signed:
        lo = -(1 << (8 * length - 1))
        hi = (1 << (8 * length - 1)) - 1
    else:
        lo = 0
        hi = (1 << (8 * length)) - 1
    return lo <= raw_value <= hi


def cpp_string_literal(value: str) -> str:
    """Return *value* as a safely-escaped C++ string literal (incl. quotes).

    Entity names are interpolated verbatim into generated C++ (the
    ``Datapoint`` name argument). A backslash or double-quote in the
    name would otherwise break the literal, so escape those characters.

    Every ``?`` is emitted as backslash-question-mark (a standard C++ escape for
    the same character): Vitosoft texts contain "??" -- the GFA code 0xFF reads
    "Fehlermeldung vorhanden (unbekannt/neu??)" -- and ``??)`` is a trigraph,
    which GCC warns about and a trigraph-enabled build would turn into ``]``.
    """
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("?", "\\?")
    return f'"{escaped}"'


def datapoint_expression(name: str, address: int, length: int) -> cg.RawExpression:
    """Build the ``Datapoint`` constructor expression.

    ``name`` is escaped; ``address`` is emitted as a 0x-prefixed 16-bit literal.
    The type is fully qualified because the expression is emitted into the
    global-scope generated ``main.cpp``.
    """
    return cg.RawExpression(f"esphome::vitohome::Datapoint({cpp_string_literal(name)}, {address:#06x}, {length})")


# The longest interval the hub's schedules can hold: deadlines compare through a
# signed 32-bit millisecond difference (poll_schedule.h, vito_clock.cpp), so
# anything from 2^31 ms (24.8 days) on looks already due and runs on every hub
# tick. External review, 2026-10-28.
POLL_INTERVAL_MAX_MS = 0x7FFFFFFF
# ESPHome's `never` (SCHEDULER_DONT_RUN); poll_schedule.h's POLL_NEVER.
POLL_NEVER_MS = 0xFFFFFFFF


def _check_interval(value, what, allow_never=False):
    ms = int(value.total_milliseconds)
    if allow_never and ms == POLL_NEVER_MS:
        return value
    if ms > POLL_INTERVAL_MAX_MS:
        raise cv.Invalid(
            f"{what} must be at most 24 days ({POLL_INTERVAL_MAX_MS} ms): the hub's schedules "
            "compare deadlines in a signed 32-bit millisecond difference, and a longer interval "
            "would run on every hub tick" + (" (use 'never' to disable polling)" if allow_never else "")
        )
    return value


def poll_update_interval(value):
    """A datapoint's `update_interval`: `never` (no polling) or at most 24 days."""
    return _check_interval(cv.update_interval(value), "update_interval", allow_never=True)


def _validate_link_timing(config):
    """``link_timing`` sets the link's pauses; each protocol's link has its own."""
    if CONF_LINK_TIMING not in config:
        return config
    protocol = str(config[CONF_PROTOCOL])
    for key in config[CONF_LINK_TIMING]:
        owners = LINK_TIMING_POINTS[key][2]
        if protocol not in owners:
            raise cv.Invalid(
                f"'{key}' is a timing point of the {' and '.join(owners)} link; the {protocol} link has none",
                path=[CONF_LINK_TIMING, key],
            )
    return config


def _validate_raw_access(config):
    """``unsafe_raw_writes`` widens ``raw_access: unrestricted``, which needs the
    raw lane it queues on."""
    unrestricted = config.get(CONF_RAW_ACCESS) == RAW_ACCESS_UNRESTRICTED
    if config.get(CONF_UNSAFE_RAW_WRITES) and not unrestricted:
        raise cv.Invalid(
            f"'{CONF_UNSAFE_RAW_WRITES}' needs '{CONF_RAW_ACCESS}: {RAW_ACCESS_UNRESTRICTED}'",
            path=[CONF_UNSAFE_RAW_WRITES],
        )
    if unrestricted and config.get(CONF_RAW_QUEUE_SIZE, 0) == 0:
        raise cv.Invalid(
            f"'{CONF_RAW_ACCESS}: {RAW_ACCESS_UNRESTRICTED}' sends its telegrams on the raw lane; "
            f"set '{CONF_RAW_QUEUE_SIZE}' (1 for one operation at a time)",
            path=[CONF_RAW_ACCESS],
        )
    return config


def _probe_read(value):
    """One probe read as example/catalogs/probes.json writes it: "AAAA/L", the
    hex address and the length (default 1), or a bare address. Probes read the
    unit's own space; the display rules they serve exist for P300 and KW only."""
    if isinstance(value, int):
        address, length = value, 1
    else:
        text = cv.string_strict(value).strip()
        if ":" in text:
            raise cv.Invalid(f"probe read {text!r}: probes read the unit's own address space, without an access mode")
        address_text, _, length_text = text.partition("/")
        try:
            address = int(address_text, 16)
            length = int(length_text) if length_text else 1
        except ValueError as err:
            raise cv.Invalid(f"probe read {text!r}: expected AAAA or AAAA/L (hex address, length)") from err
    if not 0 <= address <= 0xFFFF:
        raise cv.Invalid(f"probe read address 0x{address:X} is not 16 bit")
    if not 1 <= length <= SETUP_PROBE_MAX_LENGTH:
        raise cv.Invalid(f"probe read length {length} is outside 1..{SETUP_PROBE_MAX_LENGTH}")
    return [address, length]


SETUP_PROBE_LIST_SCHEMA = cv.Schema(
    {
        # The device id the list is for; without one, the list of any id that
        # has none of its own.
        cv.Optional(CONF_DEVICE): cv.hex_int_range(min=0, max=0xFFFF),
        # Its id in example/catalogs/probes.json, which the finder decodes it by.
        cv.Required(CONF_LIST): cv.All(cv.string_strict, cv.Length(min=1, max=24)),
        cv.Required(CONF_READS): cv.All(cv.ensure_list(_probe_read), cv.Length(min=1, max=SETUP_PROBE_MAX_READS)),
    }
)


def _validate_setup_probe(config):
    """One list per device id and one without; P300 or KW only (GWG has no
    display rules to evaluate); and the identification it runs after."""
    lists = config.get(CONF_SETUP_PROBE)
    if not lists:
        return config
    if str(config[CONF_PROTOCOL]) == "GWG":
        raise cv.Invalid(
            f"'{CONF_SETUP_PROBE}' reads what Vitosoft's display rules test, and GWG units have none; remove it",
            path=[CONF_SETUP_PROBE],
        )
    if config.get(CONF_IDENTIFY_DEVICE) is False:
        raise cv.Invalid(
            f"'{CONF_SETUP_PROBE}' picks its list by the identification; it needs '{CONF_IDENTIFY_DEVICE}'",
            path=[CONF_SETUP_PROBE],
        )
    seen = set()
    for n, entry in enumerate(lists):
        device = entry.get(CONF_DEVICE, -1)
        if device in seen:
            which = "without a device" if device < 0 else f"for device 0x{device:04X}"
            raise cv.Invalid(f"a second probe list {which}", path=[CONF_SETUP_PROBE, n])
        seen.add(device)
    return config


def _validate_time_sync(config):
    """``time_sync`` needs a ``time_id`` to pull the current time from."""
    if CONF_TIME_SYNC in config and CONF_TIME_ID not in config:
        raise cv.Invalid(
            f"'{CONF_TIME_SYNC}' requires '{CONF_TIME_ID}' to select a time source (e.g. a homeassistant or sntp time:)",
            path=[CONF_TIME_SYNC],
        )
    return config


CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(VitoHomeComponent),
            cv.Optional(CONF_PROTOCOL, default="P300"): cv.enum(PROTOCOLS, upper=True),
            # On for every protocol unless set; the default is applied in to_code.
            cv.Optional(CONF_IDENTIFY_DEVICE, visibility=cv.Visibility.ADVANCED): cv.boolean,
            # After the identification, read what Vitosoft's display rules
            # test and log the bytes in the finder link (setup_probe.h). The
            # catalog finder's setup firmware writes it.
            cv.Optional(CONF_SETUP_PROBE, visibility=cv.Visibility.ADVANCED): cv.ensure_list(SETUP_PROBE_LIST_SCHEMA),
            # Runs with `url`, the finder link with the setup values, once the
            # identification and the setup probe are done, and again on
            # send_finder_link() (button type finder_link).
            cv.Optional(CONF_ON_FINDER_LINK): automation.validate_automation({}),
            # Log every Optolink telegram (>>> TX / <<< RX) under the
            # 'vitohome.frames' tag. Compile-time: off costs nothing.
            cv.Optional(CONF_LOG_FRAMES, default=False, visibility=cv.Visibility.ADVANCED): cv.boolean,
            # Optional system-time sync: write the device clock (default
            # 0x088E, overridable via time_sync.clock_address) from a time
            # source when it drifts. Inert unless time_id is set.
            cv.Optional(CONF_TIME_ID): cv.use_id(time_.RealTimeClock),
            cv.Optional(CONF_TIME_SYNC): TIME_SYNC_SCHEMA,
            # Capacity of the interactive scan console's lane. Each slot costs
            # sizeof(RawOp) (~38 bytes on a 32-bit target), reserved once at
            # setup().
            #
            # DEFAULT 0: this lane serves one feature -- queue_raw_read/write
            # and the scan_result text_sensor -- and that feature is a debug
            # tool, so it is opt-in. Time sync does NOT use this lane (it is a
            # VitoClock entity on the read/write lanes), so there is no minimum
            # and no cross-check against time_id.
            #
            # Size it to the largest burst you intend: a one-off raw read from a
            # button needs 1; a RANGE SWEEP needs depth proportional to its
            # count (example/vitohome-scanner-raw.yaml uses 256). The required
            # depth cannot be derived here -- the lane is driven from lambdas,
            # and the shipped sweep's count is a Home Assistant action parameter
            # chosen at runtime. An enqueue against an unallocated lane is
            # rejected with a warning naming this option.
            cv.Optional(CONF_RAW_QUEUE_SIZE, default=0, visibility=cv.Visibility.ADVANCED): cv.int_range(min=0, max=1024),
            # queue_raw_op(): `standard` refuses it; `unrestricted` sends any
            # telegram that does not change the controller (reads, probes of
            # unnamed codes, the writes the raw lane already makes);
            # unsafe_raw_writes adds the rest -- P300 physical / EEPROM writes,
            # KW GFA_WRITE / PROZESS_WRITE, a GWG EEPROM pair as given,
            # payloads with unnamed codes.
            cv.Optional(CONF_RAW_ACCESS, default=RAW_ACCESS_STANDARD, visibility=cv.Visibility.ADVANCED): cv.one_of(
                RAW_ACCESS_STANDARD, RAW_ACCESS_UNRESTRICTED, lower=True
            ),
            cv.Optional(CONF_UNSAFE_RAW_WRITES, default=False, visibility=cv.Visibility.ADVANCED): cv.boolean,
            # The link's pauses (KW): after the device's ENQ before the 01,
            # after an answer before the next chained telegram. Defaults 20 ms
            # and 25 ms; anything else is a diagnostic setting and logged as a
            # warning at boot.
            cv.Optional(CONF_LINK_TIMING, visibility=cv.Visibility.ADVANCED): LINK_TIMING_SCHEMA,
            # The last bytes and results with µs times, for a failure that the
            # frame log merges or misses (vito_recorder.h).
            cv.Optional(CONF_RECORDER, visibility=cv.Visibility.ADVANCED): RECORDER_SCHEMA,
        }
    )
    .extend(cv.polling_component_schema("60s"))
    .extend(uart.UART_DEVICE_SCHEMA),
    _validate_time_sync,
    _validate_raw_access,
    _validate_link_timing,
    _validate_setup_probe,
)


# ---------------------------------------------------------------------------
# Cross-platform final validation
#
# A platform schema cannot see which protocol its hub speaks. Two protocol-level
# constraints therefore have to be checked once the whole config is known.
_ADDRESS_DOMAINS = ("sensor", "binary_sensor", "text_sensor", "number", "select", "switch", "text", "event", "climate")

# GWG addresses a single byte: the GWG codec (gwg_encode()) refuses any
# address above 0xFF, as upstream VitoWiFi does. vcontrold's GWG device (ID
# 2053, "V200WB2 ID=2053 Protokoll:GWG_VBEM") uses single-byte addresses too
# (0x63, 0xF8, 0x22, 0x01, 0x17), where KW and P300 use 16-bit ones.
# Consequence: a catalog generated for a P300/KW device -- 16-bit Vitosoft
# addresses -- is meaningless under `protocol: GWG`. (A catalog generated for a
# Vitosoft GWG_* device token is NOT: those tables are already 8-bit, 4066 of
# 4143 events across all 22 GWG tokens, and gen_catalog.py drops the rest. See
# its --protocol flag.) At runtime a rejected packet never leaves the hub's
# dispatch lane, so ONE such entity at the front of the read or write queue
# stalls that lane (and everything behind it) permanently.
# That failure mode is exactly why this must be a hard `esphome config` error.
# The check spans every platform that carries a 16-bit address: the flat
# address/state_address keys, climate's target_address, and climate's nested
# operating_mode block (handled in _entity_gwg_addresses below).
_ADDRESS_KEYS = ("address", "state_address", "target_address")

# climate: nests its Betriebsart command/state addresses one level down.
_CLIMATE_OPERATING_MODE = "operating_mode"
_NESTED_ADDRESS_KEYS = ("address", "state_address")


def _entity_gwg_addresses(entity):
    """Yield (key_path, address) for every Optolink address this entity config
    carries, including a sensor's parts and climate's nested operating_mode
    block."""
    for key in _ADDRESS_KEYS:
        addr = entity.get(key)
        if addr is not None:
            yield key, addr
    for n, part in enumerate(entity.get(CONF_PARTS) or ()):
        yield f"{CONF_PARTS}[{n}].{CONF_ADDRESS}", part[CONF_ADDRESS]
    operating_mode = entity.get(_CLIMATE_OPERATING_MODE)
    if isinstance(operating_mode, dict):
        for key in _NESTED_ADDRESS_KEYS:
            addr = operating_mode.get(key)
            if addr is not None:
                yield f"{_CLIMATE_OPERATING_MODE}.{key}", addr


def _entity_access_slots(entity):
    """Yield (key_path, access_or_None) for every place this entity config COULD
    carry an access mode -- present or not.

    Mirrors _entity_gwg_addresses: climate is the one platform whose datapoints
    are not all at the top level, and its two channels (setpoint at
    target_address, Betriebsart at operating_mode.address) are separately
    addressed, so they carry separate access modes. The Betriebsart slot exists
    only when the optional operating_mode block does.

    Yielding absent slots too is what lets the "writable entity must state its
    mode" check below know which key to name."""
    yield CONF_ACCESS, entity.get(CONF_ACCESS)
    operating_mode = entity.get(_CLIMATE_OPERATING_MODE)
    if isinstance(operating_mode, dict):
        yield f"{_CLIMATE_OPERATING_MODE}.{CONF_ACCESS}", operating_mode.get(CONF_ACCESS)


def _validate_rpc_prefix(full, hub_id):
    """`prefix:` only with `access: rpc`."""
    for domain, entity in _entities_for_hub(full, _RPC_CHECK_DOMAINS, hub_id):
        if CONF_PREFIX in entity and str(entity.get(CONF_ACCESS)) != ACCESS_RPC:
            raise cv.Invalid(
                f"{domain} '{_entity_name(entity)}' sets '{CONF_PREFIX}', which is the parameter of a "
                f"remote procedure call and means nothing without 'access: {ACCESS_RPC}'.",
                path=[CONF_PREFIX],
            )


def _validate_access_spaces(full, hub_id, protocol):
    """Every `access:` against ACCESS_SPACES: only under a protocol that has a
    telegram for it, and on a platform that writes only where it is written.

    The second half is a config error rather than a runtime one: the hub refuses
    a write in a space without a write telegram permanently (send_write_), and
    the write lane drops a permanent refusal and logs -- so the entity would
    look completely normal in Home Assistant and just never reach the device.
    GWG's KMBUS modes are such spaces (the wiki gives no write TYPE byte for
    either); `rpc` and `gfa` never reach a writing platform's schema."""
    for domain, entity in _entities_for_hub(full, (*_ACCESS_DOMAINS, "button"), hub_id):
        for key, access in _entity_access_slots(entity):
            if access is None:
                continue
            space = ACCESS_SPACES[str(access)]
            if protocol not in space.protocols:
                raise cv.Invalid(
                    f"{domain} '{_entity_name(entity)}' sets '{key}: {access}', but protocol '{protocol}' "
                    f"{space.refusal.format(protocol=protocol)}",
                    path=key.split("."),
                )
            if domain in _WRITE_DOMAINS and not space.writable:
                raise cv.Invalid(
                    f"{domain} '{_entity_name(entity)}' sets {key}: {access}, but that access mode is read-only -- "
                    f"the protocol defines no write telegram for it, so the engine would refuse every write and "
                    f"the entity would silently never reach the device. Use a writable access mode, or declare "
                    f"this datapoint as a read-only sensor.",
                    path=key.split("."),
                )


def _entities_for_hub(full, domains, hub_id):
    for domain in domains:
        for entity in full.get(domain, []):
            if entity.get("platform") != "vitohome":
                continue
            if entity.get(CONF_VITOHOME_ID) not in (None, hub_id):
                continue  # targets a different hub
            yield domain, entity


# Entity-registering platform domains: each vitohome entry in one of these
# registers exactly one VitoEntityBase via register_entity(). (Connectivity
# binary_sensors, refresh buttons and device_id/scan_result text_sensors early-return onto the
# link / device-id / raw-result lanes and never reach register_entity(); climate
# is handled separately below because it contributes one or two channels.)
_ENTITY_DOMAINS = ("sensor", "binary_sensor", "text_sensor", "number", "select", "switch", "text", "event", "button")

# Internal, codegen-only key: the entity-registry capacity computed by
# _final_validate and consumed by to_code. Not a user-facing YAML option.
_CONF_ENTITY_CAPACITY = "_entity_capacity"


def _entity_capacity_upper_bound(full, hub_id, has_clock):
    """Upper bound on register_entity() calls for one hub, used to size entities_.

    Deliberately an UPPER bound, never exact: FixedVector::push_back silently
    drops pushes past capacity, so an undercount would lose entities, while an
    overcount only wastes a pointer or two. Sources of (safe) slack versus the
    runtime count: connectivity binary_sensors and device_id/scan_result
    text_sensors register on other lanes rather than as entities, and a climate
    without operating_mode has one channel, not the two assumed here.
    register_entity() also guards the dangerous direction -- it marks the
    component failed rather than dropping silently -- if this bound is ever low.
    """
    n = sum(1 for _domain, _entity in _entities_for_hub(full, _ENTITY_DOMAINS, hub_id))
    # Each climate contributes a setpoint channel plus at most one mode channel.
    n += 2 * sum(1 for _domain, _entity in _entities_for_hub(full, ("climate",), hub_id))
    # A sensor with parts registers one entity per part after the first.
    n += sum(len(e[CONF_PARTS]) - 1 for _d, e in _entities_for_hub(full, ("sensor",), hub_id) if CONF_PARTS in e)
    if has_clock:
        n += 1  # VitoClock, registered in setup() under VITOHOME_TIME_SYNC
    return n


def _entity_name(entity):
    return entity.get(CONF_NAME, entity.get(CONF_ID, "<unnamed>"))


def _final_validate(config):
    protocol = str(config[CONF_PROTOCOL])
    full = fv.full_config.get()
    hub_id = config[CONF_ID]

    _validate_rpc_prefix(full, hub_id)
    _validate_access_spaces(full, hub_id, PROTOCOLS[protocol])

    if protocol == "GWG":
        # System-time sync cannot work under GWG, at any address.
        #
        # GWG has no 8-byte DateTimeBCD clock datapoint at all: the Vitosoft
        # data models its clock as three separate 1-byte registers
        # (GWG_Uhrzeit_Wochentag~0x0074, _Stunde~0x0075, _Minute~0x0076), which
        # is a different read/write shape entirely -- not something
        # clock_address can point at. And the default 0x088E is over GWG's
        # 8-bit address space, so the GWG codec rejects it on every
        # single attempt.
        #
        # Without this check the feature is not broken-and-obvious, it is
        # broken-and-quiet: the config validates, the boot log prints a clock
        # dump_config block, and the only symptom is one engine warning per sync
        # interval -- hours apart, easily missed. Reject at config time instead.
        if CONF_TIME_ID in config:
            raise cv.Invalid(
                "system-time sync is not supported under the GWG protocol. GWG has no 8-byte "
                "date/time datapoint -- its clock is three separate 1-byte registers (weekday "
                "0x74 / hour 0x75 / minute 0x76), which this component does not implement -- and "
                "the default clock_address 0x088E is outside GWG's single-byte address space, so "
                "the engine would reject every request. Remove 'time_id' from the vitohome hub.",
                path=[CONF_TIME_ID],
            )

        for domain, entity in _entities_for_hub(full, _ADDRESS_DOMAINS, hub_id):
            for key, addr in _entity_gwg_addresses(entity):
                if addr > 0xFF:
                    raise cv.Invalid(
                        f"{domain} '{_entity_name(entity)}' uses {key} 0x{addr:04X}, but the GWG "
                        f"protocol addresses a single byte (0x00..0xFF) -- the engine rejects the "
                        f"request, which would permanently stall its dispatch lane at runtime. GWG "
                        f"uses its own 8-bit address space, so a catalog generated for a P300/KW "
                        f"device does not apply to it. Generate from a Vitosoft GWG_* device token "
                        f"instead (scripts/gen_catalog.py picks the GWG rules up from the token, or "
                        f"pass --protocol GWG)."
                    )

        # A writable GWG entity must STATE its access mode; the physical default
        # is never right for a write. Across all 22 Vitosoft GWG device tokens
        # (4143 events) the writable datapoints are EEPROM_WRITE (1082) and
        # BE_WRITE (280) -- and ZERO PHYSICAL_WRITE (see FCWRITE_TO_GWG_ACCESS
        # in scripts/gen_catalog.py, which counts them). So an unstated mode
        # silently emits 0xC8, a write telegram no documented GWG datapoint
        # uses, at an address whose meaning is mode-dependent -- i.e. a write to
        # a datapoint other than the intended one, with no error anywhere.
        #
        # This breaks no generated catalog: _is_writable() only calls a GWG
        # datapoint writable when its write mode equals its read mode, and a
        # blank FCRead resolves to "" which equals no write mode, so a
        # generated writable GWG entity always carries an explicit access:.
        # Only hand-written configs are affected.
        for domain, entity in _entities_for_hub(full, _WRITE_DOMAINS, hub_id):
            for key, access in _entity_access_slots(entity):
                if access is None:
                    raise cv.Invalid(
                        f"{domain} '{_entity_name(entity)}' writes but does not set '{key}'. "
                        f"Under GWG the access mode is half a datapoint's identity (the same "
                        f"address means different things in different modes), and it cannot be "
                        f"defaulted for a write: no Vitosoft GWG datapoint uses PHYSICAL_WRITE, "
                        f"so the implicit mode would emit a write telegram that matches no "
                        f"documented datapoint -- writing to something other than what you "
                        f"intended, silently. Set '{key}' explicitly (writable modes: physical, "
                        f"virtual, eeprom, xram, port, be; Vitosoft's writable GWG datapoints "
                        f"are eeprom or be), or declare this datapoint as a read-only sensor. "
                        f"scripts/gen_catalog.py emits the right value from Vitosoft's own "
                        f"FCRead/FCWrite fields.",
                        path=key.split("."),
                    )

        # An EEPROM write carries one cell's complement pair per frame, and the
        # engine refuses a wider one (gwg_encode()). A text
        # entity has no `length`: it always writes a whole day program.
        for domain, entity in _entities_for_hub(full, _WRITE_DOMAINS, hub_id):
            if str(entity.get(CONF_ACCESS)) != "eeprom":
                continue
            if domain == "text":
                raise cv.Invalid(
                    f"text '{_entity_name(entity)}' writes an {SCHALTZEITEN_LENGTH}-byte switching-time "
                    f"program with 'access: eeprom', but a GWG EEPROM write sets one cell, so the "
                    f"engine would refuse every write. Use another access mode.",
                    path=[CONF_ACCESS],
                )
            if entity.get(CONF_LENGTH, 1) > 1:
                raise cv.Invalid(
                    f"{domain} '{_entity_name(entity)}' writes {entity[CONF_LENGTH]} bytes with "
                    f"'access: eeprom', but a GWG EEPROM write sets one cell. Use length: 1, or one "
                    f"entity per cell.",
                    path=[CONF_LENGTH],
                )

        # Read-only entities: WARN rather than reject. Unlike the write case
        # above, defaulting to physical here is defensible -- Vitosoft emits
        # rows with a blank FCRead, and gen_catalog.py deliberately maps blank
        # to physical ("no access row" -> the engine default), so a missing
        # mode is not necessarily a mistake. But it is still an assumption
        # being made silently about a datapoint's identity, and if it is wrong
        # the entity publishes a plausible-looking number from the wrong
        # register. Say so once per entity and let the person decide; erroring
        # would force `access: physical` onto every datapoint about which
        # Vitosoft itself says nothing, which trains people to paste a value
        # they have not thought about.
        _readonly_access_domains = tuple(d for d in _ACCESS_DOMAINS if d not in _WRITE_DOMAINS)
        for domain, entity in _entities_for_hub(full, _readonly_access_domains, hub_id):
            if CONF_ADDRESS not in entity and CONF_PARTS not in entity:
                continue  # hub-fed: connectivity, device_id, scan_result
            for key, access in _entity_access_slots(entity):
                if access is None:
                    _LOGGER.warning(
                        "%s '%s' does not set '%s'; assuming physical. Under GWG the same "
                        "address means different datapoints in different access modes (in "
                        "GWG_VBES_00, address 0x01 is five datapoints across four modes), so if "
                        "physical is not this datapoint's mode the entity will publish a "
                        "plausible-looking value read from the wrong register. "
                        "scripts/gen_catalog.py emits the right value from Vitosoft's own "
                        "FCRead field.",
                        domain,
                        _entity_name(entity),
                        key,
                    )

    # There is deliberately NO P300 read-length check here. The warning that used
    # to live at this spot cited a 40-byte read at 0x7362 failing on hardware.
    # That address was fabricated by the catalog generator (block base +
    # BytePosition), and a 2-byte read at the same address fails identically --
    # so the observation says nothing about length. See MAX_P300_READ_LENGTH.

    # Codegen sizing (all protocols): a conservative upper bound on this hub's
    # register_entity() count, so entities_ can be a single-allocation
    # FixedVector. Computed here because the full config -- every platform's
    # entities -- is visible; read back in to_code(). This mutates the live
    # config node in place (final-validate return values are discarded).
    config[_CONF_ENTITY_CAPACITY] = _entity_capacity_upper_bound(full, hub_id, CONF_TIME_ID in config)


def _validate_stop_bits(value):
    # Compared numerically, not via final_validate_device_schema(stop_bits=2):
    # usb_uart channels store stop bits as the strings "1"/"1.5"/"2", which that
    # helper compared with `!=` against the int until esphome/esphome#20161
    # (first released in 2026.10.0). A usb_uart Optolink head configured
    # correctly for 8E2 would otherwise be rejected on every older ESPHome.
    if float(value) != 2:
        raise cv.Invalid(f"vitohome requires 2 stop bits (8E2) for the uart referenced by {CONF_UART_ID}, got {value}")
    return value


# Every protocol here runs at a nominal 4800 baud. Some old controllers run
# their clock off-nominal: their ENQ arrives at 4800, but their answers and our
# requests are garbled. Such units are reported to answer at 4600 or 5200 (#35).
# The band admits those and nothing a typo would produce, such as 9600.
_NOMINAL_BAUD_RATE = 4800
_BAUD_RATE_TOLERANCE = 0.10
_MIN_BAUD_RATE = round(_NOMINAL_BAUD_RATE * (1 - _BAUD_RATE_TOLERANCE))
_MAX_BAUD_RATE = round(_NOMINAL_BAUD_RATE * (1 + _BAUD_RATE_TOLERANCE))


def _validate_baud_rate(value):
    if not _MIN_BAUD_RATE <= value <= _MAX_BAUD_RATE:
        raise cv.Invalid(
            f"vitohome requires {_NOMINAL_BAUD_RATE} baud for the uart referenced by {CONF_UART_ID}, got {value}. "
            f"A controller with a drifting clock may need a nearby rate, so {_MIN_BAUD_RATE}-{_MAX_BAUD_RATE} "
            f"is accepted."
        )
    if value != _NOMINAL_BAUD_RATE:
        _LOGGER.warning(
            "vitohome: the Optolink uart runs at %s baud instead of %s. Use this only for a controller "
            "whose clock is off-nominal: its ENQ (0x05) arrives at %s baud but its reads go unanswered.",
            value,
            _NOMINAL_BAUD_RATE,
            _NOMINAL_BAUD_RATE,
        )
    return value


# The Optolink line settings are fixed by the protocol (8E2, nominally 4800
# baud, for every protocol this component speaks), so a mismatched `uart:`
# block is a config error. This replaces both runtime checks --
# UARTDevice::check_uart_settings() in dump_config(), deprecated upstream and
# removed in ESPHome 2027.3.0, and the hub's own validate_uart_() in setup().
# The latter read the bus back through UARTComponent::get_parity(), which on
# usb_uart channels returned NONE before esphome/esphome#20161 and so
# mark_failed() a correctly wired 8E2 head (SoulSolistice/esphome_vitohome#19).
# require_tx/require_rx apply to native UARTs only; usb_uart has no pins to
# declare. Stop bits and baud rate are checked by _uart_line_final_validate.
_uart_final_validate = uart.final_validate_device_schema(
    "vitohome",
    require_tx=True,
    require_rx=True,
    data_bits=8,
    parity="EVEN",
)
_uart_line_final_validate = cv.Schema(
    {
        cv.Required(CONF_UART_ID): fv.id_declaration_match_schema(
            cv.Schema(
                {
                    cv.Required(CONF_STOP_BITS): _validate_stop_bits,
                    cv.Required(CONF_BAUD_RATE): _validate_baud_rate,
                },
                extra=cv.ALLOW_EXTRA,
            )
        )
    },
    extra=cv.ALLOW_EXTRA,
)


def _final_validate_with_uart(config):
    # Each validator is called on the LIVE config node, never chained through
    # cv.All: a cv.Schema returns a COPY (in which id_declaration_match_schema
    # has also replaced uart_id with the bus's config dict), so a chained
    # successor would see neither the original uart_id nor the live node --
    # _final_validate would write _CONF_ENTITY_CAPACITY into a throwaway copy
    # and to_code() would KeyError on it. ESPHome discards final-validate return
    # values anyway. _final_validate stays callable on its own so the unit
    # tests can drive it without a uart bus.
    _uart_final_validate(config)
    _uart_line_final_validate(config)
    _final_validate(config)


FINAL_VALIDATE_SCHEMA = _final_validate_with_uart


async def to_code(config):
    # The engine is the component's own top-level optolink_*.h files, which
    # ESPHome copies with the rest: no library to register, no include path.

    # The VITOHOME_* gates below (protocol select, LOG_FRAMES, TIME_SYNC) are
    # emitted as global -D build flags, not via cg.add_define(). ESPHome's
    # contributor guide steers layout-affecting gates toward cg.add_define()
    # (developers.esphome.io/contributing/code) for two reasons: build-wide
    # consistency -- every TU sees the same #ifdef state, avoiding ODR
    # violations -- and tooling visibility, since the checked-in
    # esphome/core/defines.h declares every USE_* so clangd/IDEs can resolve
    # guarded paths. A global -D already delivers the first: it is applied to
    # every TU (platformio build_flags / native CMakeLists), so there is no
    # per-TU divergence and no ODR hazard. The second does NOT transfer to an
    # out-of-tree component -- it cannot add symbols to ESPHome's checked-in
    # defines.h -- so cg.add_define() would buy no extra IDE resolution here.
    # The build-flag form is kept deliberately; a considered deviation.

    # Build-time protocol selection: emit exactly one VITOHOME_PROTOCOL_* flag,
    # which selects the engine via protocol_select.h.
    #
    # NOTE: cv.enum returns the *key* the user typed (an EnumValue str), with the
    # mapped value only in .enum_value. Interpolating the key directly emitted
    # -DVITOHOME_PROTOCOL_VS1 for `protocol: VS1`, a flag protocol_select.h does
    # not recognise -- so the VS1/VS2 aliases silently built the default P300
    # engine. Normalise through PROTOCOLS so the flag is always one of
    # P300/KW/GWG, the tokens protocol_select.h's #if chain actually checks.
    protocol = PROTOCOLS[str(config[CONF_PROTOCOL])]
    cg.add_build_flag(f"-DVITOHOME_PROTOCOL_{protocol}")
    if protocol == "GWG":
        # GWG reads are confirmed on three 0x2053 units. Of the writes only
        # EEPROM writes are, on one unit, and not every access mode answers on
        # every unit (docs/gwg_protocol.md).
        _LOGGER.warning(
            "vitohome protocol 'GWG': reads are confirmed on hardware. Of the writes only EEPROM "
            "writes are (one unit, written and read back); the other write types are NOT, and "
            "not every access mode answers on every unit. See docs/gwg_protocol.md, and please "
            "report results.",
        )

    if config[CONF_LOG_FRAMES]:
        # Frame logging lives in the UART adapter (vito_uart_interface.h), which
        # is where the request/response boundaries are actually known. A build
        # flag rather than a runtime setter, so a production build carries no
        # RX buffer and no per-byte branch.
        cg.add_build_flag("-DVITOHOME_LOG_FRAMES")

    var = cg.new_Pvariable(config[CONF_ID])
    # Size entities_ ahead of every platform's register_entity(), before the
    # first await: a platform resumes as soon as the hub variable exists, and
    # an await here (the UART's variable, when the UART comes later in the
    # config) would let its register_entity() statements go first. The
    # capacity is _final_validate's upper bound (_entity_capacity_upper_bound).
    cg.add(var.reserve_entities(config[_CONF_ENTITY_CAPACITY]))
    # A setter, not a define: a new commit then rebuilds main.cpp only.
    cg.add(var.set_source_revision(component_revision()))
    await cg.register_component(var, config)
    await uart.register_uart_device(var, config)

    # The hub-fed sensor tables (M4) can only be emitted once every platform has
    # registered its entities, so record the hub and schedule the FINAL step.
    # A single _HUB_VAR suffices because MULTI_CONF is False (one hub only); see
    # register_hub_sensor for what would change if multiple hubs were allowed.
    CORE.data.setdefault("vitohome", {})[_HUB_VAR] = var
    CORE.add_job(_emit_hub_sensor_tables)

    # Identification reads 0xF8..0xFB once at boot (plus the burner-control
    # chip at 0x7650 on P300/KW). Default ON for every protocol, all
    # HARDWARE-CONFIRMED: VScotHO1_72 (0x20CB) dumps "HW=0x03 SW=0x51" over
    # P300 (log 2026-07-04) and KW (2026-07-03; the block read at 0x00F8 falls
    # back to four length-1 reads there), and GWG reads 0xF8..0xFB in the
    # virtual access mode (issue #21: 0x2053 HW=0x01 SW=0x7A).
    # `identify_device: false` is the opt-out.
    cg.add(var.set_identify_device(config.get(CONF_IDENTIFY_DEVICE, True)))
    for n, entry in enumerate(config.get(CONF_SETUP_PROBE, [])):
        reads = cg.ArrayInitializer(
            *[cg.RawExpression(f"{{0x{address:04X}, {length}}}") for address, length in entry[CONF_READS]],
            multiline=True,
        )
        table = cg.static_const_array(
            ID(f"{config[CONF_ID]}_setup_probe_{n}", is_declaration=True, type=SetupProbeRead), reads
        )
        cg.add(
            var.add_setup_probe_list(
                entry.get(CONF_DEVICE, -1),
                cg.RawExpression(cpp_string_literal(entry[CONF_LIST])),
                table,
                len(entry[CONF_READS]),
            )
        )
    for conf in config.get(CONF_ON_FINDER_LINK, []):
        await automation.build_callback_automation(var, "add_on_finder_link_callback", [(cg.std_string, "url")], conf)

    # Raw-lane capacity is applied before setup() reserves the lane. Emitted
    # unconditionally so the generated main.cpp states the size it runs with.
    cg.add(var.set_raw_queue_capacity(config[CONF_RAW_QUEUE_SIZE]))
    timing_point = vitohome_ns.namespace("optolink").enum("TimingPoint", is_class=True)
    for key, (point, _, _) in LINK_TIMING_POINTS.items():
        if key in config.get(CONF_LINK_TIMING, {}):
            cg.add(var.set_link_timing(getattr(timing_point, point), config[CONF_LINK_TIMING][key].total_milliseconds))
    if CONF_RECORDER in config:
        recorder = config[CONF_RECORDER]
        cg.add_build_flag("-DVITOHOME_RECORDER")
        freeze_on = 0
        for trigger in recorder[CONF_FREEZE_ON]:
            freeze_on |= RECORDER_FREEZE[trigger]
        cg.add(var.set_recorder(recorder[CONF_SIZE], recorder[CONF_AFTER], freeze_on, recorder[CONF_DUMP_ON_FREEZE]))
        if recorder[CONF_PERSIST]:
            cg.add_build_flag(f"-DVITOHOME_RECORDER_PERSIST={recorder[CONF_SIZE]}")
    if config[CONF_RAW_ACCESS] == RAW_ACCESS_UNRESTRICTED:
        cg.add_build_flag("-DVITOHOME_RAW_UNRESTRICTED")
        _LOGGER.warning(
            "vitohome raw_access: unrestricted -- queue_raw_op() sends any telegram of any layer. "
            "A reverse-engineering setting; remove it from a production config."
        )
        if config[CONF_UNSAFE_RAW_WRITES]:
            cg.add_build_flag("-DVITOHOME_RAW_UNSAFE_WRITES")
            _LOGGER.warning(
                "vitohome unsafe_raw_writes: true -- queue_raw_op() may write EEPROM, physical "
                "memory and the burner control. Use it only knowing what each telegram does."
            )

    # Optional system-time sync. The build flag compiles the now()-using paths
    # in the hub only when a time source is configured, so a build without
    # time_id pulls in no dependency on the time component.
    if CONF_TIME_ID in config:
        time_var = await cg.get_variable(config[CONF_TIME_ID])
        cg.add(var.set_time_source(time_var))
        cg.add_build_flag("-DVITOHOME_TIME_SYNC")
        sync = config.get(CONF_TIME_SYNC) or TIME_SYNC_SCHEMA({})
        # TIME_SYNC_SCHEMA({}) above supplies every default, clock_address
        # included, so the address is always explicit here even when the user
        # omitted the whole time_sync: block.
        cg.add(
            var.set_time_sync(
                int(sync[CONF_INTERVAL].total_milliseconds),
                int(sync[CONF_DRIFT_THRESHOLD].total_seconds),
                sync[CONF_SYNC_ON_BOOT],
                sync[CONF_CLOCK_ADDRESS],
            )
        )
        if sync[CONF_WEEKDAY_BASE] != WEEKDAY_BASE_AUTO:
            cg.add(var.set_clock_weekday_base(WEEKDAY_BASES.index(sync[CONF_WEEKDAY_BASE]) - 1))
