"""The device listing: which protocols a device id talks.

Vitosoft records no protocol. ``devices.toml`` next to this module holds one
``[[device]]`` per device id, seeded from the openv device table and
confirmed by reports from units. The export copies it into ``resolve.json``
(``devices``), where the catalog finder lists the controllers and reads their
protocols.

stdlib only (tomllib), like the rest of the generator.
"""

from __future__ import annotations

import os
import tomllib

DEFAULT_PATH = os.path.join(os.path.dirname(__file__), "devices.toml")

PROTOCOLS = ("P300", "KW", "GWG")
GUESS = "guess"  # the source of protocols no unit or table backs
_REQUIRED = ("id", "protocols", "source")
_OPTIONAL = ("controller", "products", "confirmed", "reports", "note")


class ListingError(ValueError):
    """A [[device]] table that cannot be used."""


def parse(data: dict, origin: str = "devices.toml") -> dict[str, dict]:
    """``{"20CB": {...}}`` from the parsed TOML, keyed by the id in 4 hex digits.
    The values keep the TOML fields except ``id``, with empty ones left out."""
    out: dict[str, dict] = {}
    for n, row in enumerate(data.get("device", ()), 1):
        where = f"{origin}: device {n}"
        unknown = set(row) - set(_REQUIRED) - set(_OPTIONAL)
        if unknown:
            raise ListingError(f"{where}: unknown field(s) {', '.join(sorted(unknown))}")
        missing = [k for k in _REQUIRED if k not in row]
        if missing:
            raise ListingError(f"{where}: missing {', '.join(missing)}")
        ident = row["id"]
        if not isinstance(ident, int) or not 0 <= ident <= 0xFFFF:
            raise ListingError(f"{where}: id must be a 16-bit integer, not {ident!r}")
        key = f"{ident:04X}"
        if key in out:
            raise ListingError(f"{where}: id 0x{key} is listed twice")
        protocols = row["protocols"]
        if not protocols or any(p not in PROTOCOLS for p in protocols) or len(set(protocols)) != len(protocols):
            raise ListingError(f"{where}: protocols must name each of {', '.join(PROTOCOLS)} at most once")
        confirmed = row.get("confirmed", [])
        if any(p not in protocols for p in confirmed):
            raise ListingError(f"{where}: confirmed names a protocol that protocols does not")
        if confirmed and not row.get("reports"):
            raise ListingError(f"{where}: confirmed needs the reports behind it")
        if confirmed and row["source"] == GUESS:
            raise ListingError(f"{where}: a confirmed protocol is no guess; name the report as the source")
        entry = {k: row[k] for k in (*_OPTIONAL, "protocols", "source") if row.get(k)}
        out[key] = dict(sorted(entry.items()))
    return out


def load(path: str = DEFAULT_PATH) -> dict[str, dict]:
    with open(path, "rb") as fh:
        return parse(tomllib.load(fh), os.path.basename(path))
