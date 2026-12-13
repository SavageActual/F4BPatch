"""Native reader/writer for Fallout 4 behaviour .hkx files (hk_2014.1.0-r1 packfiles).

  read(bytes, db)   -> packfile.Packfile  (the same object model the XML reader gives)
  write(pf, db)     -> bytes

Each object read from a binary keeps its original bytes as a template (HkObj.raw);
the writer starts from that template and overwrites only the members it knows, so
bytes that are not serialised members (runtime fields, padding, Bethesda
additions) survive unchanged.
"""
from __future__ import annotations

import math
import struct

from . import container
from .reflect import (ClassDB, Layout, Member, member_size, T_BOOL, T_CHAR, T_INT8, T_UINT8,
                      T_INT16, T_UINT16, T_INT32, T_UINT32, T_INT64, T_UINT64, T_REAL,
                      T_VECTOR4, T_QUAT, T_MATRIX3, T_ROTATION, T_QSTRANSFORM, T_MATRIX4,
                      T_TRANSFORM, T_POINTER, T_ARRAY, T_ENUM, T_STRUCT, T_SIMPLEARRAY,
                      T_CSTRING, T_ULONG, T_FLAGS, T_HALF, T_STRINGPTR, T_VARIANT, SIZE)
from ..packfile import HkObj, Packfile, Ref, StrList, Struct, StructList, TokList

INT_FMT = {T_CHAR: "<b", T_INT8: "<b", T_UINT8: "<B", T_INT16: "<h", T_UINT16: "<H",
           T_INT32: "<i", T_UINT32: "<I", T_INT64: "<q", T_UINT64: "<Q", T_ULONG: "<Q",
           T_HALF: "<H"}
ENUM_FMT = {T_INT8: "<b", T_UINT8: "<B", T_INT16: "<h", T_UINT16: "<H", T_INT32: "<i",
            T_UINT32: "<I"}
NFLOATS = {T_VECTOR4: 4, T_QUAT: 4, T_MATRIX3: 12, T_ROTATION: 12, T_QSTRANSFORM: 12,
           T_MATRIX4: 16, T_TRANSFORM: 16}
STRING_TYPES = (T_CSTRING, T_STRINGPTR)
DATA_SECTION = 2
_GROUP = __import__("re").compile(r"\([^)]*\)")


class HkxError(ValueError):
    pass


# ------------------------------------------------------------------ value text

def fmt_float(b: bytes) -> str:
    v = struct.unpack("<f", b)[0]
    if math.isnan(v) or math.isinf(v):
        return "nan:0x%08x" % struct.unpack("<I", b)[0]
    for p in (6, 7, 8, 9):
        s = "%.*g" % (p, v)
        if struct.pack("<f", float(s)) == b:
            return s if ("." in s or "e" in s or "n" in s) else s + ".0"
    return repr(v)


def parse_float(s: str) -> bytes:
    s = s.strip()
    if s.startswith("nan:"):
        return struct.pack("<I", int(s[4:], 16))
    return struct.pack("<f", float(s))


def _floats(b: bytes, n: int) -> str:
    vals = [fmt_float(b[i * 4:i * 4 + 4]) for i in range(n)]
    return "(" + " ".join(vals) + ")" if n == 4 else \
        "".join("(" + " ".join(vals[i:i + 4]) + ")" for i in range(0, n, 4))


def _parse_floats(s: str, n: int) -> bytes:
    toks = s.replace("(", " ").replace(")", " ").split()
    if len(toks) != n:
        raise HkxError(f"expected {n} numbers in {s!r}")
    return b"".join(parse_float(t) for t in toks)


# ------------------------------------------------------------------ reading

class _Reader:
    def __init__(self, c: container.Container, db: ClassDB):
        self.c, self.db = c, db
        self.d = c.data
        self.ids = {off: "#%04d" % (i + 1) for i, (off, _) in enumerate(self.d.virtual)}

    def cstr(self, off):
        e = self.d.data.index(b"\0", off)
        return self.d.data[off:e].decode("latin-1")

    def scalar(self, m: Member, t: int, b: bytes):
        if t == T_BOOL:
            return {0: "false", 1: "true"}.get(b[0], str(b[0]))
        if t == T_REAL:
            return fmt_float(b)
        if t in NFLOATS:
            return _floats(b, NFLOATS[t])
        if t in (T_ENUM, T_FLAGS):
            return str(struct.unpack(ENUM_FMT.get(m.sub, "<i"), b)[0])
        if t in INT_FMT:
            return str(struct.unpack(INT_FMT[t], b)[0])
        return b.hex()

    def pointer(self, at):
        g = self.d.glob.get(at)
        if g is None:
            return Ref(None)
        sec, dst = g
        if dst not in self.ids:
            raise HkxError(f"pointer at {at:#x} targets {dst:#x}, which is not an object")
        return Ref(self.ids[dst])

    def string(self, at):
        dst = self.d.local.get(at)
        return Ref(None) if dst is None else self.cstr(dst)

    def value(self, m: Member, base: int, owner: str):
        at = base + m.offset
        t = m.type
        if m.carray > 1 and t not in (T_STRUCT,):
            one = SIZE.get(t if t not in (T_ENUM, T_FLAGS) else m.sub, 0)
            return TokList(self.scalar(m, t, self.d.data[at + i * one:at + (i + 1) * one])
                           for i in range(m.carray))
        if t == T_POINTER:
            return self.pointer(at)
        if t in STRING_TYPES:
            return self.string(at)
        if t == T_STRUCT:
            return self.struct(m.struct, at)
        if t == T_VARIANT:
            return self.pointer(at)
        if t in (T_ARRAY, T_SIMPLEARRAY):
            n = struct.unpack_from("<i", self.d.data, at + 8)[0]
            dst = self.d.local.get(at)
            sub = m.sub
            if n <= 0 or dst is None:
                return StructList() if sub == T_STRUCT else (StrList() if sub in STRING_TYPES else TokList())
            if sub == T_STRUCT:
                lay = self.db.structs[m.struct]
                return StructList(self.struct(m.struct, dst + i * lay.size) for i in range(n))
            if sub in STRING_TYPES:
                return StrList(self.string(dst + 8 * i) for i in range(n))
            if sub in (T_POINTER, T_VARIANT):
                step = 8 if sub == T_POINTER else 16
                return TokList(self.pointer(dst + step * i) for i in range(n))
            es = SIZE.get(sub if sub not in (T_ENUM, T_FLAGS) else 4)
            if es is None:
                raise HkxError(f"{owner}.{m.name}: unsupported array element type {sub}")
            fake = Member(m.name, sub, 0, 0)
            return TokList(self.scalar(fake, sub, self.d.data[dst + i * es:dst + (i + 1) * es])
                           for i in range(n))
        size = member_size(m, self.db.structs)
        return self.scalar(m, t, self.d.data[at:at + size])

    def struct(self, sid, base):
        lay = self.db.structs[sid]
        if lay.opaque:
            return Struct({"@bytes": self.d.data[base:base + lay.size].hex()})
        return Struct((m.name, self.value(m, base, sid)) for m in lay.members if m.serialized)

    def objects(self):
        out = {}
        offs = [o for o, _ in self.d.virtual] + [len(self.d.data)]
        for i, (off, cls) in enumerate(self.d.virtual):
            lay = self.db.classes.get(cls)
            if lay is None:
                raise HkxError(f"class {cls} is not known (no layout); cannot convert this file")
            params = Struct((m.name, self.value(m, off, cls)) for m in lay.members if m.serialized)
            o = HkObj(self.ids[off], cls, "0x%08x" % self.c.classes.get(cls, 0), params)
            o.raw = self.d.data[off:off + lay.size]
            out[o.id] = o
        return out


def read(blob: bytes, db: ClassDB) -> Packfile:
    c = container.read(blob)
    r = _Reader(c, db)
    objects = r.objects()
    sec, top = c.contents
    pf = Packfile({"classversion": "11", "contentsversion": c.version,
                   "toplevelobject": r.ids.get(top, next(iter(objects)))}, objects)
    pf.classnames = list(c.classes.items())          # keep the original class list order
    pf.user_tag = c.user_tag
    return pf


# ------------------------------------------------------------------ writing

class _Writer:
    def __init__(self, pf: Packfile, db: ClassDB):
        self.pf, self.db = pf, db
        self.data = bytearray()
        self.local = {}            # src -> dst (insertion order = write order)
        self.glob = []             # (src, object id)
        self.virtual = []
        self.offsets = {}

    def align(self, n, fill=b"\0"):
        while len(self.data) % n:
            self.data += fill

    # -- scalar encoding into a buffer at a position
    def put(self, buf, at, m: Member, t: int, v):
        if t == T_BOOL:
            b = {"true": 1, "false": 0}.get(v.strip().lower()) if isinstance(v, str) else None
            buf[at] = b if b is not None else int(v)
        elif t == T_REAL:
            buf[at:at + 4] = parse_float(v)
        elif t in NFLOATS:
            n = NFLOATS[t]
            buf[at:at + 4 * n] = _parse_floats(v, n)
        elif t in (T_ENUM, T_FLAGS):
            fmt = ENUM_FMT.get(m.sub, "<i")
            struct.pack_into(fmt, buf, at, _int(v, fmt, self.db.enums))
        elif t in INT_FMT:
            struct.pack_into(INT_FMT[t], buf, at, _int(v, INT_FMT[t], self.db.enums))
        else:
            b = bytes.fromhex(v)
            buf[at:at + len(b)] = b

    # -- members: inline part now, out-of-line data queued
    def inline(self, buf, base, abs_base, m: Member, v, pending):
        at = base + m.offset
        t = m.type
        if m.carray > 1 and t != T_STRUCT:
            one = SIZE.get(t if t not in (T_ENUM, T_FLAGS) else m.sub, 0)
            for i, x in enumerate(list(v)[:m.carray]):
                self.put(buf, at + i * one, m, t, x)
            return
        if t in (T_POINTER, T_VARIANT):
            buf[at:at + 8] = b"\0" * 8
            pending.append(("ptr", abs_base + m.offset, v))
        elif t in STRING_TYPES:
            buf[at:at + 8] = b"\0" * 8
            if isinstance(v, str):
                pending.append(("str", abs_base + m.offset, v))
        elif t == T_STRUCT:
            lay = self.db.structs[m.struct]
            self.struct_inline(buf, at, abs_base + m.offset, lay, v, pending)
        elif t in (T_ARRAY, T_SIMPLEARRAY):
            n = len(v)
            if m.sub in NFLOATS and NFLOATS[m.sub] > 4:
                n = sum(len(_GROUP.findall(x)) for x in v) // (NFLOATS[m.sub] // 4)
            buf[at:at + 8] = b"\0" * 8
            struct.pack_into("<i", buf, at + 8, n)
            if t == T_ARRAY:
                struct.pack_into("<I", buf, at + 12, (n | 0x80000000) & 0xFFFFFFFF)
            if n:
                pending.append(("arr", abs_base + m.offset, (m, v)))
        else:
            self.put(buf, at, m, t, v)

    def struct_inline(self, buf, at, abs_at, lay: Layout, v, pending):
        if lay.opaque:
            b = bytes.fromhex(v.get("@bytes", "")) if isinstance(v, dict) else b""
            buf[at:at + len(b)] = b
            return
        for m in lay.members:
            if m.serialized and m.name in v:
                self.inline(buf, at, abs_at, m, v[m.name], pending)

    # -- out-of-line data, in member order, each member's data padded to 16
    def flush(self, pending, top=True):
        for kind, src, v in pending:
            if kind == "ptr":
                if isinstance(v, Ref) and v.target is not None:
                    self.glob.append((src, v.target))
                continue
            if kind == "str":
                self.local[src] = len(self.data)
                self.data += v.encode("latin-1") + b"\0"
                if top:
                    self.align(16)
                continue
            m, items = v
            sub = m.sub
            self.align(16)
            start = len(self.data)
            self.local[src] = start
            inner = []
            if sub == T_STRUCT:
                lay = self.db.structs[m.struct]
                blob = bytearray(lay.size * len(items))
                for i, it in enumerate(items):
                    self.struct_inline(blob, i * lay.size, start + i * lay.size, lay, it, inner)
                self.data += blob
            elif sub in STRING_TYPES:
                self.data += b"\0" * (8 * len(items))
                strs = [(start + 8 * i, s) for i, s in enumerate(items) if isinstance(s, str)]
                for p, s in strs:
                    self.align(2)
                    self.local[p] = len(self.data)
                    self.data += s.encode("latin-1") + b"\0"
            elif sub in (T_POINTER, T_VARIANT):
                step = 8 if sub == T_POINTER else 16
                self.data += b"\0" * (step * len(items))
                for i, r in enumerate(items):
                    if isinstance(r, Ref) and r.target is not None:
                        self.glob.append((start + step * i, r.target))
            else:
                es = SIZE.get(sub if sub not in (T_ENUM, T_FLAGS) else 4)
                fake = Member(m.name, sub, 0, 0)
                if sub in NFLOATS and NFLOATS[sub] > 4:
                    # XML gives one token per (x y z w) group; regroup into elements
                    groups = [g for it in items for g in _GROUP.findall(it)]
                    per = NFLOATS[sub] // 4
                    items = ["".join(groups[i:i + per]) for i in range(0, len(groups), per)]
                blob = bytearray(es * len(items))
                for i, it in enumerate(items):
                    self.put(blob, i * es, fake, sub, it)
                self.data += blob
            if inner:
                self.flush(inner, top=True)
            if top:
                self.align(16)

    def object(self, o: HkObj):
        lay = self.db.classes.get(o.cls)
        if lay is None:
            raise HkxError(f"class {o.cls} has no layout; cannot write it")
        self.align(16)
        off = len(self.data)
        self.offsets[o.id] = off
        self.virtual.append((off, o.cls))
        raw = getattr(o, "raw", None)
        buf = bytearray(raw if raw and len(raw) == lay.size else b"\0" * lay.size)
        pending = []
        for m in lay.members:
            if m.serialized and m.name in o.params:
                self.inline(buf, 0, off, m, o.params[m.name], pending)
            elif not m.serialized and m.type == T_ARRAY and not raw:
                struct.pack_into("<I", buf, m.offset + 12, 0x80000000)
        self.data += buf
        self.flush(pending)

    def run(self, order):
        for oid in order:
            self.object(self.pf.objects[oid])
        self.align(16)
        glob = {}
        for src, target in self.glob:
            if target not in self.offsets:
                raise HkxError(f"pointer to missing object {target}")
            glob[src] = (DATA_SECTION, self.offsets[target])
        return glob


def _int(v, fmt, enums=None):
    if isinstance(v, str):
        v = v.strip()
        if v in ("true", "false"):
            return int(v == "true")
        if v and (v[0].isalpha() or v[0] == "_"):          # enum / flag names (HKXPack XML)
            n = 0
            for part in v.split("|"):
                part = part.strip()
                if part.isdigit():
                    n |= int(part)
                    continue
                val = (enums or {}).get(part)
                if val is None:
                    raise HkxError(f"unknown or ambiguous enum value name {part!r}")
                n |= val
            return _int(str(n), fmt)
        n = int(v, 0) if v.lower().startswith(("0x", "-0x")) else int(float(v)) if "." in v else int(v)
    else:
        n = int(v)
    bits = struct.calcsize(fmt) * 8
    if fmt[-1].isupper():
        n &= (1 << bits) - 1
    return n


def default_order(pf: Packfile) -> list:
    """Havok's object order: depth-first from the top object, following pointers in
    member order (array elements in place)."""
    seen, order = set(), []
    from ..packfile import iter_refs

    def visit(oid):
        stack = [oid]
        while stack:
            x = stack.pop()
            if x in seen or x not in pf.objects:
                continue
            seen.add(x)
            order.append(x)
            kids = [r.target for _, _, r in iter_refs(pf.objects[x].params) if r.target]
            stack.extend(reversed(kids))
    visit(pf.top)
    order += [k for k in pf.objects if k not in seen]
    return order


def write(pf: Packfile, db: ClassDB, order=None) -> bytes:
    w = _Writer(pf, db)
    order = order or default_order(pf)
    glob = w.run(order)
    used = []
    for o in order:
        c = pf.objects[o].cls
        if c not in used:
            used.append(c)
    names = [n for n, _ in getattr(pf, "classnames", [])] or ["hkClass", "hkClassMember",
                                                               "hkClassEnum", "hkClassEnumItem"]
    names += [c for c in used if c not in names]
    sigs = dict(getattr(pf, "classnames", []))
    for o in pf.objects.values():
        sigs.setdefault(o.cls, int(o.sig, 16) if o.sig else 0)
    for n in names:
        sigs.setdefault(n, db.signatures.get(n, 0))
    cn_sec, name_offs = container.classnames_section({n: sigs[n] for n in names})
    data = container.Section("__data__", bytes(w.data), dict(w.local), glob, w.virtual)
    types = container.Section("__types__", b"")
    c = container.Container(getattr(pf, "user_tag", 0), pf.attrs.get("contentsversion",
                            "hk_2014.1.0-r1"), [cn_sec, types, data],
                            {n: sigs[n] for n in names}, (2, w.offsets[pf.top]), 0x15, name_offs)
    return container.write(c)
