"""Independent reader of the Vitosoft export. Shares no code with scripts/.

Regex over the raw text, row by row, instead of ElementTree: the tables are flat
(<table><Col>text</Col>...</table>), so a second method can disagree with the
first. Pickled, since DPDefinitions.xml is 212 MB."""

import html
import os
import pickle
import re
import sys

TABLES = [
    "ecnDatapointType",
    "ecnDataPointTypeEventTypeLink",
    "ecnEventType",
    "ecnEventTypeEventValueTypeLink",
    "ecnEventValueType",
    "ecnEventTypeGroup",
    "ecnEventTypeEventTypeGroupLink",
    "ecnDisplayConditionGroup",
    "ecnDisplayCondition",
    "ecnCulture",
]
COL = re.compile(r"<(\w+)(?:\s[^>]*)?>([^<]*)</\1>|<(\w+)(?:\s[^>]*)?/>")


def text(path):
    with open(path, "rb") as f:
        b = f.read()
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return b.decode("utf-16")
    return b.decode("utf-8-sig")


def rows(t, name):
    for m in re.finditer(rf"<{name}(?:\s[^>]*)?>(.*?)</{name}>", t, re.DOTALL):
        r = {}
        for c in COL.finditer(m.group(1)):
            if c.group(1):
                r[c.group(1)] = html.unescape(c.group(2)).strip()
            else:
                r[c.group(3)] = ""
        yield r


def convert(data, cache):
    t = text(os.path.join(data, "DPDefinitions.xml"))
    out = {}
    for n in TABLES:
        out[n] = list(rows(t, n))
    del t
    out["access"] = {r["ID"]: r for r in rows(text(os.path.join(data, "ecnEventType.xml")), "EventType")}
    out["ident"] = list(rows(text(os.path.join(data, "ecnDataPointType.xml")), "DataPointType"))
    for lang in ("de", "en"):
        x = text(os.path.join(data, f"Textresource_{lang}.xml"))
        d = {}
        for m in re.finditer(r"<TextResource\b([^>]*)/?>", x):
            a = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1)))
            if "Label" in a and "Value" in a:
                d[html.unescape(a["Label"])] = (a.get("CultureId"), html.unescape(a["Value"]))
        out["text_" + lang] = d
    with open(cache, "wb") as f:
        pickle.dump(out, f, protocol=5)


if __name__ == "__main__":
    convert(sys.argv[1], sys.argv[2])
