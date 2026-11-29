"""`setup_probe:` on the hub: the lists the catalog finder's setup firmware
writes (example/catalogs/probes.json), read after the identification
(components/vitohome/setup_probe.h).
"""

import os
import sys

import pytest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import esphome.config_validation as cv  # noqa: E402
from esphome.const import CONF_PROTOCOL  # noqa: E402

from components.vitohome import (  # noqa: E402
    CONF_DEVICE,
    CONF_IDENTIFY_DEVICE,
    CONF_LIST,
    CONF_READS,
    CONF_SETUP_PROBE,
    SETUP_PROBE_LIST_SCHEMA,
    _probe_read,
    _validate_setup_probe,
)


@pytest.mark.parametrize(
    "value,expected",
    [
        ("7700/1", [0x7700, 1]),
        ("572E/2", [0x572E, 2]),
        ("7700", [0x7700, 1]),
        (0x7754, [0x7754, 1]),
        ("0a10/8", [0x0A10, 8]),
    ],
)
def test_a_read_is_address_and_length(value, expected):
    assert _probe_read(value) == expected


@pytest.mark.parametrize(
    "value,message",
    [
        ("eeprom:05/1", "own address space"),
        ("7700/9", "outside 1..8"),
        ("7700/0", "outside 1..8"),
        ("X700/1", "expected AAAA"),
        ("10000/1", "16 bit"),
    ],
)
def test_a_bad_read_is_refused(value, message):
    with pytest.raises(cv.Invalid, match=message):
        _probe_read(value)


def test_a_list_takes_device_list_and_reads():
    out = SETUP_PROBE_LIST_SCHEMA({CONF_DEVICE: 0x20CB, CONF_LIST: "20CB-2ffdf5", CONF_READS: ["7700/1", "2520"]})
    assert out[CONF_READS] == [[0x7700, 1], [0x2520, 1]]


def _hub(lists, protocol="P300", identify=True):
    return {CONF_PROTOCOL: protocol, CONF_IDENTIFY_DEVICE: identify, CONF_SETUP_PROBE: lists}


def _list(device=None):
    out = {CONF_LIST: "x", CONF_READS: [[0x7700, 1]]}
    if device is not None:
        out[CONF_DEVICE] = device
    return out


def test_lists_per_device_and_one_default_pass():
    _validate_setup_probe(_hub([_list(0x20CB), _list(0x20C2), _list()]))


def test_two_lists_for_one_device_are_refused():
    with pytest.raises(cv.Invalid, match="0x20CB"):
        _validate_setup_probe(_hub([_list(0x20CB), _list(0x20CB)]))


def test_two_default_lists_are_refused():
    with pytest.raises(cv.Invalid, match="without a device"):
        _validate_setup_probe(_hub([_list(), _list()]))


def test_gwg_is_refused():
    with pytest.raises(cv.Invalid, match="GWG"):
        _validate_setup_probe(_hub([_list()], protocol="GWG"))


def test_it_needs_the_identification():
    with pytest.raises(cv.Invalid, match=CONF_IDENTIFY_DEVICE):
        _validate_setup_probe(_hub([_list()], identify=False))
