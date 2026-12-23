"""The catalogs against the raw Vitosoft rows.

rawload.py reads the XML and rawcheck.py compares; neither uses scripts/. Where a
catalog differs from its raw row on purpose, expected.tsv has the datapoint, the
number of catalogs in de and in en, and what differs, both values written out.
The differences found have to be that list exactly: one more, one fewer or
another value fails.

    VITOSOFT_DATA=<export> python verify/raw.py [fields | writes | complete | fresh]
    ... --catalogs DIR    check the catalogs in DIR/{de,en}, not a fresh export
    ... --accept          take the check's differences over into expected.tsv,
                          each new line printed

fields    every entity reads its raw row's bytes, as the value and with the name,
          unit and texts Vitosoft gives them
writes    every writable entity writes only what its raw row allows, and its
          states, presets and procedures do what they are called
complete  every raw row is an entity, or left out for a stated reason
fresh     the committed catalogs are what the generator writes from the export

Without a name, all four.
"""

import filecmp
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import tomllib

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
CATALOGS = ROOT / "example" / "catalogs"
EXPECTED = HERE / "expected.tsv"
LANGS = LANGS_IN_FILE = ("de", "en")
CATALOG_COUNT = 201
INPUTS = ("DPDefinitions.xml", "ecnEventType.xml", "ecnDataPointType.xml", "Textresource_de.xml", "Textresource_en.xml")

# Why each class of difference is right; a class without a line here fails.
REASONS = {
    "NAME of a program day is another": "labels.toml: Vitosoft copied the names of circuit 2's programs from circuit 1",
    "sign: entity signed, declared Int, no border": "div2 and div10 are signed by default; temperatures go below 0",
    "sign: entity signed, declared Byte, no border": "the same, declared Byte with two bytes",
    "sign: entity signed, declared Int4, no border": "div10 energy counters, far below the sign bit",
    "sign: entity signed, declared Int4, no border (hardware finding)": "confirmed.toml",
    "sign: entity signed, declared Int, no border (hardware finding)": "confirmed.toml",
    "sign: entity signed, declared Int, border < 0": "a negative border is signed",
    "sign: entity signed, declared Byte, border < 0": "a negative border is signed",
    "sign: entity signed, declared Int4, border < 0": "a negative border is signed",
    "sign: entity unsigned, declared SInt, border >= 0": "never below 0, where both read alike",
    "sign: entity unsigned, declared SInt, no border": "a duration or an energy only counts up",
    "sign: entity unsigned, declared SInt4, no border": "a duration or an energy only counts up",
    "numeric entity for a non-numeric conversion": "the raw value, without the converted unit",
    "read length is not the block": "a part number read alone",
    "enum reads fewer bytes than the raw field": "every option fits the bytes read, which the check tests",
    "binary_sensor reads one byte of a wider field": "the low byte holds the flag",
    "FIELD differs": "the option values need more bytes than declared; a NOTE says so",
    "FIELD differs (hardware finding)": "confirmed.toml",
    "VALUE differs": "row_fixes.py: the row beside it has the conversion",
    "VALUE differs, row has a stale-looking factor": "the factor is a copy of the last MultOffset row's",
    "VALUE differs, fractional stepping": "limits and step give the scale, or row_fixes.py",
    "VALUE differs (hardware finding)": "confirmed.toml",
    "OPTION label differs": "labels.toml: a manual, or which of two Vitosoft texts holds",
    "OPTION value not in the raw list": "a fault of the service manual the export lacks",
    "no raw row of this device (hardware finding)": "confirmed.toml adds or defines it",
    "number step differs": "mult2 and mult5 write whole raw steps only; heat-pump rows give the step in raw units",
    "NUMBER allows more than the raw borders": "row_fixes.py: the lower limit in tenths is below the raw number",
    "number allows less than the raw borders": "row_fixes.py: raw limits of a scaled row; or the range two rows share",
    "state is read at another row": "the command's effective state has a register of its own on this unit",
    "SWITCH value not in the raw list": "the export names one state only; a NOTE or labels.toml says so",
    "SWITCH states are not named yes and no": "send and do not send; one state unnamed, as above",
    "WRITABLE option has two texts in the raw data": "the same thing twice, or settled in labels.toml",
    "OPTION has two texts in the raw data": "read-only: German shows the description, the others the UI text",
    "HIDDEN though Vitosoft shows it": "a row declared as a power is left out by a finding; the energy row has the rule",
    "NAME is not Vitosoft's": "labels.toml: a service manual's name, or one Vitosoft copied from another datapoint",
    "NAME without its heating circuit": "one register for HC1 to HC3, which the export names three times",
    "NAME of another compressor": "the name is right: 0x161A before it is compressor 1, both have the token of 1",
    "UNIT differs": "a raw value of an unknown conversion takes no unit; cosphi has none; Sensor 7 has Sensor 10's",
    "UNIT differs (hardware finding)": "confirmed.toml",
    "FILTER hides a value of the raw range": "0xFF is the answer of an address the unit does not serve",
    "FILTER hides a value of the raw range (hardware finding)": "confirmed.toml",
}
WRITE_WORDS = ("NUMBER", "number", "SWITCH", "switch", "WRITABLE", "write", "climate", "water heater", "PROCEDURE")

# Raw rows without an entity, by reason.
LEFT_OUT = {
    "address emitted under another row",
    "rpc",
    "LON input",
    "in the comment list",
    "no address",
    "identification",
    "write only",
    "program or history read under another row",
    "gwg unreachable",
}


def is_write(cls: str) -> bool:
    return cls.startswith(WRITE_WORDS)


def export(data: str, out: pathlib.Path) -> None:
    """Both languages, side by side."""
    base = [sys.executable, "scripts/gen_catalog.py", "--data", data, "--export-all"]
    runs = [
        subprocess.Popen(
            [*base, "--culture", lang, "--out", str(out / lang)],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        for lang in LANGS
    ]
    for run in runs:
        err = run.communicate()[1]
        if run.returncode:
            raise SystemExit(f"FAIL  the export stopped: {err.strip()[-300:]}")


def raw_pickle(data: str) -> pathlib.Path:
    """The parsed export, cached under every input file and the reader itself."""
    key = hashlib.sha256((HERE / "rawload.py").read_bytes())
    for name in INPUTS:
        stat = pathlib.Path(data, name).stat()
        key.update(f"{name} {stat.st_size} {stat.st_mtime_ns}\n".encode())
    path = pathlib.Path(tempfile.gettempdir(), f"vitosoft-raw-{key.hexdigest()[:16]}.pkl")
    if not path.exists():
        part = path.with_suffix(f".{os.getpid()}")
        subprocess.run([sys.executable, str(HERE / "rawload.py"), data, str(part)], check=True, stdout=subprocess.DEVNULL)
        part.replace(path)
    return path


def compare(raw: pathlib.Path, catalogs: pathlib.Path, tmp: pathlib.Path) -> dict[str, dict]:
    """rawcheck.py's result per language."""
    base = [sys.executable, str(HERE / "rawcheck.py"), str(raw), str(catalogs)]
    results = {lang: tmp / f"{lang}.json" for lang in LANGS}
    runs = [
        subprocess.Popen([*base, "--lang", lang, "--json", str(path)], stdout=subprocess.DEVNULL)
        for lang, path in results.items()
    ]
    codes = [run.wait() for run in runs]
    if any(codes):
        raise SystemExit("FAIL  rawcheck.py stopped")
    return {lang: json.loads(path.read_text(encoding="utf-8")) for lang, path in results.items()}


Differences = dict[tuple[str, str, str], list[int]]  # (class, datapoint, detail) -> catalogs per language


def differences(results: dict[str, dict]) -> Differences:
    out = {}
    for n, result in enumerate(results.values()):
        for cls, items in result["found"].items():
            for _token, eid, text in items:
                out.setdefault((cls, eid, text), [0] * len(results))[n] += 1
    return out


def read_expected() -> Differences:
    rows = (line.split("\t") for line in EXPECTED.read_text(encoding="utf-8").splitlines()[1:])
    return {(cls, eid, text): [int(counts[LANGS_IN_FILE.index(lang)]) for lang in LANGS] for cls, eid, *counts, text in rows}


def of_check(what: str, rows: Differences) -> Differences:
    return {k: n for k, n in rows.items() if is_write(k[0]) == (what == "writes") and any(n)}


def accept(what: str, results: dict[str, dict]) -> None:
    """Takes over the differences of one check; the other's stay as they are."""
    old, new = read_expected(), of_check(what, differences(results))
    for key in sorted(new.keys() - old.keys()):
        print("NEW  ", "  ".join(key)[:400])
    other = "fields" if what == "writes" else "writes"
    rows = sorted({**of_check(other, old), **new}.items())
    lines = ["\t".join(("class", "datapoint", *LANGS_IN_FILE, "in the catalog | in the raw row"))]
    lines += ["\t".join((cls, eid, *map(str, n), text)) for (cls, eid, text), n in rows]
    EXPECTED.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def check_differences(what: str, results: dict[str, dict]) -> list[str]:
    want, have = of_check(what, read_expected()), of_check(what, differences(results))
    out = [f"{cls}: no reason given in raw.py" for cls in sorted({k[0] for k in want} - set(REASONS))]
    none = [0] * len(LANGS)
    for key in sorted(set(have) | set(want)):
        if have.get(key, none) != want.get(key, none):
            cls, eid, text = key
            counts = f"in {have.get(key, none)} catalogs, expected in {want.get(key, none)}"
            out.append(f"{eid}: {cls}, {counts} ({', '.join(LANGS)}): {text}")
    return out


def dropped() -> set[tuple[str, str]]:
    """(device, datapoint) a hardware finding takes out."""
    findings = tomllib.loads((ROOT / "scripts/vitocatalog/confirmed.toml").read_text(encoding="utf-8"))["finding"]
    out = set()
    for f in findings:
        if f["action"] == "drop":
            techs = [f["tech"]] if isinstance(f["tech"], str) else f["tech"]
            out |= {(device, tech) for device in f["devices"] for tech in techs}
    return out


def explained(row: str, drops: set[tuple[str, str]]) -> bool:
    """A left-out raw row rawcheck.py has no reason for: "TOKEN:ID:FCRead:Conversion:Tn"."""
    device, rest = row.split(":", 1)
    ident, _fc, conversion, _type = rest.rsplit(":", 3)
    tech = ident.split("~", 1)[0]
    dates = conversion in ("DateBCD", "DateTimeBCD", "IPAddress")  # `full` lists them as comments
    return dates or (device, tech) in drops or "Rohwert" in tech  # the raw twin of a converted datapoint


def check_complete(results: dict[str, dict]) -> list[str]:
    drops = dropped()
    return [
        f"{lang} left out without a reason: {row}"
        for lang, result in results.items()
        for why, rows in result["missing"].items()
        if why not in LEFT_OUT and not why.startswith("unreachable ")
        for row in rows
        if not explained(row, drops)
    ]


def check_fresh(made: pathlib.Path) -> tuple[list[str], int]:
    """Every generated file in both languages, byte for byte."""
    out, count = [], 0
    for lang in LANGS:
        files = {p.relative_to(made) for p in (made / lang).rglob("*") if p.is_file()}
        files -= {pathlib.Path(lang, name) for name in ("resolve.json", "probes.json")}  # kept one level up
        have = {p.relative_to(CATALOGS) for p in (CATALOGS / lang).rglob("*") if p.is_file()}
        out += [f"{p}: only in {'the export' if p in files else 'the repository'}" for p in sorted(files ^ have)]
        out += [f"{p}: differs" for p in sorted(files & have) if not same(made / p, CATALOGS / p)]
        count += len(files)
    return out, count


def same(a: pathlib.Path, b: pathlib.Path) -> bool:
    return filecmp.cmp(a, b, shallow=False) or a.read_bytes().replace(b"\r\n", b"\n") == b.read_bytes().replace(
        b"\r\n", b"\n"
    )


def summary(what: str, results: dict[str, dict]) -> str:
    stats = results["en"]["stats"]
    if what == "complete":
        return f"{stats['raw rows']} raw rows, {stats['raw rows emitted']} emitted, the rest left out with a reason"
    if what == "writes":
        return (
            f"{stats['writable entities']} numbers, selects and switches and {stats['weekly programs written']} program days"
        )
    kinds = ("entities matched", "weekly program days", "fault history slots", "composite entities")
    parts = [f"{stats[k]} {k}" for k in (*kinds, "added by a hardware finding", "the hub's own text sensors")]
    rest = stats["entities"] - sum(stats[k] for k in (*kinds, "added by a hardware finding", "the hub's own text sensors"))
    return f"{stats['entities']} entities: {', '.join(parts)}, {rest} not compared; {stats['companions']} companions"


def verdict(what: str, failures: list[str], line: str) -> bool:
    for text in failures[:40]:
        print("FAIL ", text[:400])
    print(f"{'FAIL' if failures else 'ok'}  {what}: {line}; {len(failures)} unexplained")
    return bool(failures)


def main(args: list[str]) -> int:
    given = pathlib.Path(args[args.index("--catalogs") + 1]) if "--catalogs" in args else None
    what = args[0] if args and not args[0].startswith("--") else "all"
    checks = ("fresh", "fields", "writes", "complete") if what == "all" else (what,)
    data = os.environ.get("VITOSOFT_DATA") or sys.exit("set VITOSOFT_DATA to the Vitosoft export")
    failed = False
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = pathlib.Path(tmp_name)
        catalogs = given or tmp / "catalogs"
        if given is None:
            export(data, catalogs)
        if "fresh" in checks:
            failures, count = check_fresh(catalogs)
            failed |= verdict("fresh", failures, f"{count} generated files in de and en")
        checks = [c for c in checks if c != "fresh"]
        results = compare(raw_pickle(data), catalogs, tmp) if checks else {}
        for check in checks:
            if "--accept" in args and check != "complete":
                accept(check, results)
            failures = [
                f"{lang}: {r['stats']['catalogs']} catalogs, not {CATALOG_COUNT}"
                for lang, r in results.items()
                if r["stats"]["catalogs"] != CATALOG_COUNT
            ]
            failures += check_complete(results) if check == "complete" else check_differences(check, results)
            line = f"per language {summary(check, results)}; {CATALOG_COUNT} catalogs, de and en"
            failed |= verdict(check, failures, line)
    return failed


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
