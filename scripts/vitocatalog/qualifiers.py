"""Words that tell entities of one name apart.

Vitosoft's names repeat within a device ("Pegel" of every RF subscriber), and
ESPHome refuses a name twice per platform. ``qualifiers.toml`` next to this
module gives the words for a technical id, by pattern and in every catalog
language; what no pattern matches is told apart by its address.

stdlib only (tomllib), like the rest of the generator.
"""

from __future__ import annotations

from collections import Counter
import functools
import os
import re
import tomllib

DEFAULT_PATH = os.path.join(os.path.dirname(__file__), "qualifiers.toml")

CULTURES = ("de", "en")
_ADDRESS = {"de": "Adresse", "en": "address"}
_BYTE = {"de": "Byte", "en": "byte"}


@functools.cache
def load(path: str = DEFAULT_PATH) -> tuple[list, dict]:
    """The patterns with their words, and the words of their groups."""
    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    rules = [(re.compile(q["tech"]), {c: q[c] for c in CULTURES}) for q in data["qualifier"]]
    return rules, data["words"]


def words(tech: str, lang: str) -> str:
    """What the id says of its entity, or "" where no pattern matches."""
    rules, tokens = load()
    # A catalog in another language has English words.
    lang = lang if lang in CULTURES else "en"
    for pattern, text in rules:
        if m := pattern.fullmatch(tech):
            said = text[lang]
            for n, group in enumerate(m.groups(), 1):
                said = said.replace(f"{{{n}}}", tokens[group][lang] if group in tokens else group)
            return said
    return ""


def tell_apart(members: list[tuple[str, str, int]], lang: str, plain: bool = True) -> list[str]:
    """A qualifier for each (id, address, byte) of one name, no two alike.

    A single member without words keeps the plain name, if *plain* is free.
    Members left alike take their address, then the byte in it, then the id: a
    finding of confirmed.toml may have an entity Vitosoft has not.
    """
    culture = lang if lang in CULTURES else "en"
    parts = [[text] if (text := words(tech, lang)) else [] for tech, _address, _byte in members]
    for step in range(3):
        count = Counter(map(tuple, parts))
        for i, (tech, address, byte) in enumerate(members):
            if count[tuple(parts[i])] == 1 and (parts[i] or plain):
                continue
            more = (
                f"{_ADDRESS[culture]} {address}" if address else "",
                f"{_BYTE[culture]} {byte}" if address else "",
                tech,
            )[step]
            parts[i] = [*parts[i], more] if more else parts[i]
    return [", ".join(p) for p in parts]
