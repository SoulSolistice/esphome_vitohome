"""The distinct write shapes of the committed catalogs, one line each, for
roundtrip.cpp. Defaults and scales come from the component's own tables.

    python verify/shapes.py
"""

from multiprocessing import Pool
import pathlib
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "components"))
from vitohome import CONVERTERS  # noqa: E402


class _Loader(yaml.CSafeLoader):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _field(e: dict) -> tuple[int, int, int, int]:
    """(block, offset, width, mask) as the write path stages it."""
    block, mask = e.get("length", 1), e.get("bit_mask", 0)
    if "byte_offset" in e:
        return block, e["byte_offset"], e.get("byte_length", 1), mask
    return block, 0, 1 if mask else block, mask


def shapes(path: pathlib.Path) -> set[tuple]:
    data = yaml.load(path.read_text(encoding="utf-8"), _Loader)
    out = set()
    for e in data.get("number") or []:
        conv = CONVERTERS[e.get("converter", "noconv")]
        signed = e.get("signed", conv.default_signed)
        scale = e.get("scale", conv.scale)
        limits = (e["min_value"], e["max_value"], e["step"])
        out.add(("N", *_field(e), int(signed), repr(float(scale)), repr(float(e.get("value_offset", 0))), *limits))
    for e in data.get("select") or []:
        out.add(("S", *_field(e), *sorted(e["options"])))
    for e in data.get("switch") or []:
        out.add(("S", *_field(e), *sorted((e.get("off_value", 0), e.get("on_value", 1)))))
    return out


if __name__ == "__main__":
    files = sorted((ROOT / "example" / "catalogs").glob("??/*.yaml"))
    with Pool(8) as pool:
        found = set().union(*pool.map(shapes, files, chunksize=8))
    for shape in sorted(found, key=str):
        print(*shape)
    print(f"{len(files)} catalogs, {len(found)} distinct write shapes", file=sys.stderr)
