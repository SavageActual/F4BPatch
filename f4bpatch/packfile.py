"""Read and write Havok packfile XML (hk_2014.1.0-r1, as produced by HKXPack for Fallout 4).

The model is deliberately generic: every <hkobject> becomes an HkObj whose params
are kept in file order. Values are one of:

    str        scalar text ("0.500000", "true", "MODE_LOOPING", "(0 0 0 0)")
    Ref        pointer to another top-level object (target is an id/key or None)
    TokList    numelements array of plain tokens and/or Refs
    StrList    numelements array of <hkcstring>
    Struct     inline <hkobject> (no name) — e.g. hkbEventProperty
    StructList numelements array of inline structs
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Iterator
from xml.sax.saxutils import escape

_TOKEN = re.compile(r"\([^)]*\)|\S+")


class Ref:
    __slots__ = ("target",)

    def __init__(self, target):
        self.target = target

    def __eq__(self, other):
        return isinstance(other, Ref) and other.target == self.target

    def __hash__(self):
        return hash(("ref", self.target))

    def __repr__(self):
        return f"Ref({self.target!r})"


class TokList(list):
    pass


class StrList(list):
    pass


class Struct(dict):
    pass


class StructList(list):
    pass


@dataclass
class HkObj:
    id: str
    cls: str
    sig: str
    params: Struct = field(default_factory=Struct)


@dataclass
class Packfile:
    attrs: dict
    objects: dict  # id -> HkObj, file order
    section: str = "__data__"

    @property
    def top(self) -> str:
        return self.attrs.get("toplevelobject")


# ----------------------------------------------------------------- parsing

def _tok(t: str):
    if t.startswith("#"):
        return Ref(t)
    if t == "null":
        return Ref(None)
    return t


def _parse_param(el):
    children = list(el)
    if "numelements" in el.attrib:
        if children and children[0].tag == "hkcstring":
            return StrList((c.text or "") for c in children)
        if children and children[0].tag == "hkobject":
            return StructList(_parse_struct(c) for c in children)
        return TokList(_tok(t) for t in _TOKEN.findall(el.text or ""))
    if children and children[0].tag == "hkobject":
        return _parse_struct(children[0])
    raw = el.text or ""
    text = raw.strip()
    if text.startswith("#") and " " not in text:
        return Ref(text)
    if text == "null":
        return Ref(None)
    # pretty-printed values start with a line break; anything else is kept exactly
    return text if raw[:1] in ("\n", "\r") or raw[:2] == "\t\t" else raw


def _parse_struct(el) -> Struct:
    s = Struct()
    for p in el:
        if p.tag == "hkparam":
            s[p.attrib["name"]] = _parse_param(p)
    return s


def load(path) -> Packfile:
    root = ET.parse(path).getroot()
    if root.tag != "hkpackfile":
        raise ValueError(f"{path}: not a Havok packfile XML (root <{root.tag}>)")
    section = root.find("hksection")
    objects = {}
    for el in section.findall("hkobject"):
        o = HkObj(el.attrib["name"], el.attrib["class"], el.attrib.get("signature", ""),
                  _parse_struct(el))
        objects[o.id] = o
    return Packfile(dict(root.attrib), objects, section.attrib.get("name", "__data__"))


# ----------------------------------------------------------------- writing

def _esc(text: str) -> str:
    """XML-escape, keeping CR/LF/TAB exact (XML parsers normalise raw line breaks)."""
    return escape(text).replace("\r", "&#13;").replace("\n", "&#10;").replace("\t", "&#9;")


def _fmt_tok(t):
    if isinstance(t, Ref):
        return t.target if t.target is not None else "null"
    return t


def _write_value(out, name, v, ind):
    pad = "\t" * ind
    n = escape(name, {'"': "&quot;"})
    if isinstance(v, StrList):
        out.append(f'{pad}<hkparam name="{n}" numelements="{len(v)}">')
        out.extend(f"{pad}\t<hkcstring>{_esc(s)}</hkcstring>" for s in v)
        out.append(f"{pad}</hkparam>")
    elif isinstance(v, StructList):
        out.append(f'{pad}<hkparam name="{n}" numelements="{len(v)}">')
        for s in v:
            _write_struct(out, s, ind + 1)
        out.append(f"{pad}</hkparam>")
    elif isinstance(v, TokList):
        if not v:
            out.append(f'{pad}<hkparam name="{n}" numelements="0"></hkparam>')
        else:
            toks = [_fmt_tok(t) for t in v]
            lines = [" ".join(toks[i:i + 16]) for i in range(0, len(toks), 16)]
            out.append(f'{pad}<hkparam name="{n}" numelements="{len(v)}">')
            out.extend(f"{pad}\t{_esc(line)}" for line in lines)
            out.append(f"{pad}</hkparam>")
    elif isinstance(v, Struct):
        out.append(f'{pad}<hkparam name="{n}">')
        _write_struct(out, v, ind + 1)
        out.append(f"{pad}</hkparam>")
    else:
        out.append(f'{pad}<hkparam name="{n}">{_esc(_fmt_tok(v))}</hkparam>')


def _write_struct(out, s, ind):
    pad = "\t" * ind
    out.append(f"{pad}<hkobject>")
    for k, v in s.items():
        _write_value(out, k, v, ind + 1)
    out.append(f"{pad}</hkobject>")


def dumps(pf: Packfile) -> str:
    out = ['<?xml version="1.0" encoding="ascii"?>']
    attrs = " ".join(f'{k}="{escape(v)}"' for k, v in pf.attrs.items())
    out.append(f"<hkpackfile {attrs}>")
    out.append(f'\t<hksection name="{pf.section}">')
    for o in pf.objects.values():
        out.append(f'\t\t<hkobject name="{o.id}" class="{o.cls}" signature="{o.sig}">')
        for k, v in o.params.items():
            _write_value(out, k, v, 3)
        out.append("\t\t</hkobject>")
    out.append("\t</hksection>")
    out.append("</hkpackfile>")
    return "\n".join(out) + "\n"


def save(pf: Packfile, path):
    with open(path, "w", encoding="ascii", errors="xmlcharrefreplace", newline="\n") as f:
        f.write(dumps(pf))


# ----------------------------------------------------------------- helpers

def iter_refs(params: dict, prefix: str = "") -> Iterator[tuple[str, int | None, Ref]]:
    """Yield (param_path, list_index_or_None, Ref) for every pointer in a param dict."""
    for name, v in params.items():
        if isinstance(v, Ref):
            yield prefix + name, None, v
        elif isinstance(v, TokList):
            for i, t in enumerate(v):
                if isinstance(t, Ref):
                    yield prefix + name, i, t
        elif isinstance(v, Struct):
            yield from iter_refs(v, f"{prefix}{name}.")
        elif isinstance(v, StructList):
            for i, s in enumerate(v):
                yield from iter_refs(s, f"{prefix}{name}[{i}].")


def map_refs(v, fn):
    """Return a deep copy of value v with every Ref target replaced by fn(target)."""
    if isinstance(v, Ref):
        return Ref(fn(v.target))
    if isinstance(v, TokList):
        return TokList(map_refs(t, fn) for t in v)
    if isinstance(v, StrList):
        return StrList(v)
    if isinstance(v, Struct):
        return Struct((k, map_refs(x, fn)) for k, x in v.items())
    if isinstance(v, StructList):
        return StructList(map_refs(s, fn) for s in v)
    return v
