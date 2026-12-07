"""Display texts from Viessmann service manuals.

Some Vitosoft names and option texts are bare codes or abbreviations
("Brennerstörung 0A", "SP-Betrieb") where a service manual names the cause.
``labels.toml`` next to this module replaces those texts. It changes what an
entity is called, never what it reads; the hardware findings (confirmed.py)
are applied first.

Each ``[[label]]`` table:

    tech      technical id of the datapoint (the catalog's ``id:``)
    devices   exact device tokens, e.g. ["GWG_VBES_03"]
    source    the manual: title, document number, edition, pages
    name      (optional) display name per catalog language, { de = .., en = .. }
    options   (optional) option texts by value, a two-digit hex key per option:
              { "0A" = { de = .., en = .. } }. A value the export lacks is
              added; the manual lists it.

stdlib only (tomllib), like the rest of the generator.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
import os
import re
import tomllib

from .models import Event, EventValue

DEFAULT_PATH = os.path.join(os.path.dirname(__file__), "labels.toml")

CULTURES = ("de", "en")
_REQUIRED = ("tech", "devices", "source")
_OPTIONAL = ("name", "options")
_HEX_KEY = re.compile(r"^[0-9A-F]{2}$")


class LabelError(ValueError):
    """A malformed label, or one that does not fit the export."""


@dataclass(frozen=True)
class Label:
    tech: str
    devices: tuple[str, ...]
    source: str
    name: dict = field(default_factory=dict)
    options: dict = field(default_factory=dict)  # value -> {culture: text}


def _texts(value, where: str) -> dict:
    if not (
        isinstance(value, dict)
        and set(value) == set(CULTURES)
        and all(isinstance(v, str) and v.strip() for v in value.values())
    ):
        raise LabelError(f"{where} must be {{ {' = .., '.join(CULTURES)} = .. }}")
    return dict(value)


def _parse(entry: dict, where: str) -> Label:
    if not isinstance(entry, dict):
        raise LabelError(f"{where}: not a table")
    unknown = sorted(set(entry) - set(_REQUIRED) - set(_OPTIONAL))
    if unknown:
        raise LabelError(f"{where}: unknown key(s) {', '.join(unknown)}")
    missing = [k for k in _REQUIRED if k not in entry]
    if missing:
        raise LabelError(f"{where}: missing {', '.join(missing)}")
    for key in ("tech", "source"):
        if not (isinstance(entry[key], str) and entry[key].strip()):
            raise LabelError(f"{where}: {key} must be a non-empty string")
    where = f"{where} ({entry['tech']})"
    devices = entry["devices"]
    if not (isinstance(devices, list) and devices and all(isinstance(d, str) and d.strip() for d in devices)):
        raise LabelError(f"{where}: devices must be a non-empty list of device tokens")
    if len(set(devices)) != len(devices):
        raise LabelError(f"{where}: devices lists a token twice")
    if "name" not in entry and "options" not in entry:
        raise LabelError(f"{where}: needs name or options")
    name = _texts(entry["name"], f"{where}: name") if "name" in entry else {}
    options: dict[int, dict] = {}
    raw = entry.get("options", {})
    if not isinstance(raw, dict) or ("options" in entry and not raw):
        raise LabelError(f"{where}: options must be a non-empty table")
    for key, texts in raw.items():
        if not _HEX_KEY.match(key):
            raise LabelError(f"{where}: option key {key!r} is not two upper-case hex digits")
        options[int(key, 16)] = _texts(texts, f"{where}: option {key}")
    return Label(tech=entry["tech"], devices=tuple(devices), source=entry["source"], name=name, options=options)


def parse(doc: dict, origin: str = "<labels>") -> list[Label]:
    """The labels of a parsed TOML document; LabelError on any defect. One
    (tech, device) pair may be named by one label only."""
    unknown = sorted(set(doc) - {"label"})
    if unknown:
        raise LabelError(f"{origin}: unknown top-level key(s) {', '.join(unknown)}")
    entries = doc.get("label", [])
    if not isinstance(entries, list):
        raise LabelError(f"{origin}: label must be an array of tables ([[label]])")
    out = [_parse(e, f"{origin}: label {i + 1}") for i, e in enumerate(entries)]
    seen: dict[tuple[str, str], int] = {}
    for i, lab in enumerate(out):
        for dev in lab.devices:
            prev = seen.setdefault((lab.tech, dev), i)
            if prev != i:
                raise LabelError(f"{origin}: labels {prev + 1} and {i + 1} both name {lab.tech} on {dev}")
    return out


def load(path: str = DEFAULT_PATH) -> list[Label]:
    with open(path, "rb") as fh:
        return parse(tomllib.load(fh), os.path.basename(path))


def _text(texts: dict, culture: str) -> str:
    return texts.get(culture) or texts["en"]


def _relabel(ev: Event, lab: Label, culture: str) -> Event:
    values = list(ev.values)
    by_value = {v.enum_address_value: i for i, v in enumerate(values)}
    for value, texts in lab.options.items():
        # German catalogs read description first, the others label
        # (transforms._enum_options); both carry the manual's text.
        text = _text(texts, culture)
        if value in by_value:
            i = by_value[value]
            values[i] = dataclasses.replace(values[i], description=texts["de"], label=text, label_de=texts["de"])
        else:
            values.append(
                EventValue(
                    name=texts["de"], enum_address_value=value, description=texts["de"], label=text, label_de=texts["de"]
                )
            )
    if lab.options and not all(v.enum_address_value is not None for v in values):
        raise LabelError(f"{lab.tech}: has options without a value; cannot place the manual's")
    if lab.options:
        values.sort(key=lambda v: v.enum_address_value)
    return dataclasses.replace(
        ev,
        name=_text(lab.name, culture) if lab.name else ev.name,
        values=values,
        labelled=lab.source,
    )


def apply(events: list[Event], token: str, labels: list[Label], culture: str) -> list[Event]:
    """*events* of device *token* with the manual's texts. Relabelled events
    are copies; the shared export rows stay untouched."""
    mine = {lab.tech: lab for lab in labels if token in lab.devices}
    if not mine:
        return events
    techs = {ev.tech for ev in events}
    for tech in mine:
        if tech not in techs:
            raise LabelError(f"{tech}: not on {token}; nothing to label")
    return [_relabel(ev, mine[ev.tech], culture) if ev.tech in mine else ev for ev in events]
