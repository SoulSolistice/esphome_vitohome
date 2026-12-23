"""Display texts from Viessmann service manuals, and which of two Vitosoft texts
holds.

Some Vitosoft names and option texts are bare codes or abbreviations
("Brennerstörung 0A", "SP-Betrieb") where a service manual names the cause.
Others contradict each other: the export's description of an option is not what
the UI text file says. ``labels.toml`` next to this module replaces those texts,
in every language alike. It changes what an
entity is called, never what it reads; the hardware findings (confirmed.py)
are applied first.

Each ``[[label]]`` table:

    tech      Vitosoft's technical id of the datapoint, or a list of them
    devices   exact device tokens, e.g. ["GWG_VBES_03"], or ["*"] for every
              device that has the datapoint
    source    the manual: title, document number, edition, pages; or what in the
              export settles it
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


def _parse(entry: dict, where: str) -> list[Label]:
    if not isinstance(entry, dict):
        raise LabelError(f"{where}: not a table")
    unknown = sorted(set(entry) - set(_REQUIRED) - set(_OPTIONAL))
    if unknown:
        raise LabelError(f"{where}: unknown key(s) {', '.join(unknown)}")
    missing = [k for k in _REQUIRED if k not in entry]
    if missing:
        raise LabelError(f"{where}: missing {', '.join(missing)}")
    if not (isinstance(entry["source"], str) and entry["source"].strip()):
        raise LabelError(f"{where}: source must be a non-empty string")
    techs = entry["tech"] if isinstance(entry["tech"], list) else [entry["tech"]]
    if not (techs and all(isinstance(t, str) and t.strip() for t in techs)):
        raise LabelError(f"{where}: tech must be a non-empty string or a list of them")
    where = f"{where} ({techs[0]})"
    devices = entry["devices"]
    if not (isinstance(devices, list) and devices and all(isinstance(d, str) and d.strip() for d in devices)):
        raise LabelError(f"{where}: devices must be a non-empty list of device tokens")
    if len(set(devices)) != len(devices):
        raise LabelError(f"{where}: devices lists a token twice")
    if "*" in devices and len(devices) > 1:
        raise LabelError(f"{where}: devices names every device and single ones")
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
    return [Label(tech=t, devices=tuple(devices), source=entry["source"], name=name, options=options) for t in techs]


def parse(doc: dict, origin: str = "<labels>") -> list[Label]:
    """The labels of a parsed TOML document; LabelError on any defect. One
    (tech, device) pair may be named by one label only."""
    unknown = sorted(set(doc) - {"label"})
    if unknown:
        raise LabelError(f"{origin}: unknown top-level key(s) {', '.join(unknown)}")
    entries = doc.get("label", [])
    if not isinstance(entries, list):
        raise LabelError(f"{origin}: label must be an array of tables ([[label]])")
    parsed = [_parse(e, f"{origin}: label {i + 1}") for i, e in enumerate(entries)]
    seen: dict[str, dict[str, int]] = {}
    for i, labels in enumerate(parsed):
        for lab in labels:
            taken = seen.setdefault(lab.tech, {})
            for dev in lab.devices:
                prev = next((n for d, n in taken.items() if dev == d or "*" in (dev, d)), None)
                if prev is not None:
                    raise LabelError(f"{origin}: labels {prev + 1} and {i + 1} both name {lab.tech} on {dev}")
            taken |= dict.fromkeys(lab.devices, i)
    return [lab for labels in parsed for lab in labels]


def load(path: str = DEFAULT_PATH) -> list[Label]:
    with open(path, "rb") as fh:
        return parse(tomllib.load(fh), os.path.basename(path))


def _text(texts: dict, culture: str) -> str:
    return texts.get(culture) or texts["en"]


def _relabel(ev: Event, lab: Label, culture: str) -> Event:
    values = list(ev.values)
    by_value = {v.enum_address_value: i for i, v in enumerate(values)}
    name = _text(lab.name, culture) if lab.name else ev.name
    changed = name != ev.name
    for value, texts in lab.options.items():
        # German catalogs read description first, the others label
        # (transforms._enum_options); both carry the manual's text.
        text = _text(texts, culture)
        old = values[by_value[value]] if value in by_value else None
        changed |= old is None or text != (old.description if culture == "de" else old.label)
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
        name=name,
        name_de=lab.name["de"] if lab.name else ev.name_de,
        values=values,
        # Nothing to explain where the language has the text already.
        labelled=lab.source if changed else "",
    )


def apply(events: list[Event], token: str, labels: list[Label], culture: str) -> list[Event]:
    """*events* of device *token* with the manual's texts. Relabelled events
    are copies; the shared export rows stay untouched."""
    techs = {ev.tech for ev in events}
    mine = {lab.tech: lab for lab in labels if token in lab.devices or ("*" in lab.devices and lab.tech in techs)}
    if not mine:
        return events
    for tech in mine:
        if tech not in techs:
            raise LabelError(f"{tech}: not on {token}; nothing to label")
    return [_relabel(ev, mine[ev.tech], culture) if ev.tech in mine else ev for ev in events]
