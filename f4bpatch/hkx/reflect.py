"""Build Havok class layouts from the user's own Fallout4.exe (or CreationKit.exe).

The game keeps Havok's reflection member tables (hkClassMember arrays: name,
class, enum, type, subtype, cArraySize, flags, offset, attributes) as plain data,
even where its code is protected. This module scans the executable for those
tables and assembles full class layouts using a small recipe that names each
class's base and identifies its own table by a hash of its member names.

No Havok or Bethesda data ships with f4bpatch: the recipe holds only class names,
base-class names and SHA-1 fingerprints. Layouts are rebuilt from the user's
executable and cached.
"""
from __future__ import annotations

import hashlib
import json
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

RECIPE = Path(__file__).with_name("recipe.json")
FORMAT = 3

# hkClassMember::Type
T_BOOL, T_CHAR, T_INT8, T_UINT8, T_INT16, T_UINT16, T_INT32, T_UINT32 = 1, 2, 3, 4, 5, 6, 7, 8
T_INT64, T_UINT64, T_REAL, T_VECTOR4, T_QUAT, T_MATRIX3, T_ROTATION, T_QSTRANSFORM = 9, 10, 11, 12, 13, 14, 15, 16
T_MATRIX4, T_TRANSFORM, T_ZERO, T_POINTER, T_FUNCPTR, T_ARRAY, T_INPLACE, T_ENUM = 17, 18, 19, 20, 21, 22, 23, 24
T_STRUCT, T_SIMPLEARRAY, T_HOMOARRAY, T_VARIANT, T_CSTRING, T_ULONG, T_FLAGS, T_HALF = 25, 26, 27, 28, 29, 30, 31, 32
T_STRINGPTR, T_RELARRAY = 33, 34
SIZE = {1: 1, 2: 1, 3: 1, 4: 1, 5: 2, 6: 2, 7: 4, 8: 4, 9: 8, 10: 8, 11: 4, 12: 16, 13: 16, 14: 48,
        15: 48, 16: 48, 17: 64, 18: 64, 20: 8, 21: 8, 22: 16, 26: 16, 27: 24, 28: 16, 29: 8,
        30: 8, 32: 2, 33: 8, 34: 4}
ALIGN = {12: 16, 13: 16, 14: 16, 15: 16, 16: 16, 17: 16, 18: 16, 20: 8, 21: 8, 22: 8, 26: 8,
         27: 8, 28: 8, 29: 8, 30: 8, 33: 8, 9: 8, 10: 8, 7: 4, 8: 4, 11: 4, 5: 2, 6: 2, 32: 2,
         34: 4}
NOT_SERIALIZED = 0x400
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,80}$")


def fingerprint(members) -> str:
    """Identity of a member table: names, types and offsets (not addresses)."""
    key = "\n".join(f"{m['name']}:{m['type']}:{m['sub']}:{m['offset']}" for m in members)
    return hashlib.sha1(key.encode()).hexdigest()[:16]


# ------------------------------------------------------------------ executable scan

class _PE:
    def __init__(self, data: bytes):
        self.d = data
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        if data[pe:pe + 4] != b"PE\0\0":
            raise ValueError("not a Windows executable")
        nsec = struct.unpack_from("<H", data, pe + 6)[0]
        osz = struct.unpack_from("<H", data, pe + 20)[0]
        opt = pe + 24
        self.base = struct.unpack_from("<Q", data, opt + 24)[0]
        self.secs = []
        for i in range(nsec):
            o = opt + osz + 40 * i
            name = data[o:o + 8].rstrip(b"\0").decode("ascii", "replace")
            vs, va, rs, ra = struct.unpack_from("<IIII", data, o + 8)
            self.secs.append((name, va, vs, ra, rs))

    def off(self, va):
        rva = va - self.base
        for _, v, vs, r, rs in self.secs:
            if v <= rva < v + max(vs, rs):
                o = rva - v
                return r + o if o < rs else None
        return None

    def cstr(self, va):
        o = self.off(va)
        if o is None:
            return None
        e = self.d.find(b"\0", o, o + 128)
        return self.d[o:e].decode("latin1") if e > o else None


def scan_tables(exe_bytes: bytes) -> list:
    """Return member runs: [[member dict, ...], ...] (consecutive hkClassMember records)."""
    p = _PE(exe_bytes)
    d = p.d
    lo_va, hi_va = p.base, p.base + 0x10000000
    names_cache = {}

    def name_at(ptr):
        if ptr in names_cache:
            return names_cache[ptr]
        s = p.cstr(ptr)
        s = s if s and IDENT.match(s) else None
        names_cache[ptr] = s
        return s

    def rec(o):
        nm, cls, enm, ts, attr = struct.unpack_from("<QQQQQ", d, o)
        if not (lo_va < nm < hi_va):
            return None
        t, st = ts & 0xFF, (ts >> 8) & 0xFF
        if t > 35 or st > 35:
            return None
        for ptr in (cls, enm, attr):
            if ptr and not (lo_va < ptr < hi_va):
                return None
        s = name_at(nm)
        if not s:
            return None
        ca = (ts >> 16) & 0xFFFF
        return {"name": s, "cls": cls, "type": t, "sub": st,
                "carray": ca - 0x10000 if ca >= 0x8000 else ca,
                "flags": (ts >> 32) & 0xFFFF, "offset": (ts >> 48) & 0xFFFF}

    runs = []
    for name, va, vs, ra, rs in p.secs:
        if name not in (".rdata", ".data"):
            continue
        o, hi = ra, ra + rs - 0x28
        while o < hi:
            r = rec(o)
            if not r:
                o += 8
                continue
            run = [r]
            q = o + 0x28
            while q < hi:
                r2 = rec(q)
                if not r2:
                    break
                run.append(r2)
                q += 0x28
            runs.append(run)
            o = q
    if not runs:
        raise ValueError("no Havok reflection tables found in this executable")
    return runs


ENUM_NAME = re.compile(r"^[A-Z][A-Z0-9_]{2,80}$")


def scan_enums(exe_bytes: bytes) -> dict:
    """Havok enum items ({int value; const char* name}) -> {NAME: value}; ambiguous -> None."""
    p = _PE(exe_bytes)
    d = p.d
    lo_va, hi_va = p.base, p.base + 0x10000000
    seen = {}

    def item(o):
        val, pad, ptr = struct.unpack_from("<iIQ", d, o)
        if pad or not (lo_va < ptr < hi_va):
            return None
        s = p.cstr(ptr)
        return (s, val) if s and ENUM_NAME.match(s) else None

    for name, va, vs, ra, rs in p.secs:
        if name not in (".rdata", ".data"):
            continue
        o, hi = ra, ra + rs - 16
        while o < hi:
            it = item(o)
            if not it:
                o += 8
                continue
            while o < hi and it:
                n, v = it
                if n in seen and seen[n] != v:
                    seen[n] = None
                else:
                    seen.setdefault(n, v)
                o += 16
                it = item(o) if o < hi else None
    return seen


def index_subruns(runs, max_len=64) -> dict:
    """fingerprint -> member list, for every contiguous sub-run with rising offsets."""
    idx = {}
    for run in runs:
        n = len(run)
        for i in range(n):
            for j in range(i + 1, min(n, i + max_len) + 1):
                if j - i > 1 and run[j - 1]["offset"] < run[j - 2]["offset"]:
                    break
                fp = fingerprint(run[i:j])
                idx.setdefault(fp, []).append(run[i:j])
    return idx


# ------------------------------------------------------------------ layouts

@dataclass
class Member:
    name: str
    type: int
    sub: int
    offset: int
    carray: int = 0
    flags: int = 0
    struct: str | None = None      # struct layout id for STRUCT / ARRAY<STRUCT>

    @property
    def serialized(self):
        return not (self.flags & NOT_SERIALIZED)


@dataclass
class Layout:
    name: str
    size: int
    align: int
    members: list = field(default_factory=list)
    opaque: bool = False           # bytes kept verbatim (layout not recoverable)


def member_size(m: Member, structs: dict) -> int:
    t = m.type
    if t == T_STRUCT:
        s = structs[m.struct].size if m.struct in structs else 0
    elif t in (T_ENUM, T_FLAGS):
        s = SIZE.get(m.sub, 4)
    else:
        s = SIZE.get(t, 0)
    return s * max(1, m.carray)


def member_align(m: Member, structs: dict) -> int:
    t = m.type
    if t == T_STRUCT:
        return structs[m.struct].align if m.struct in structs else 4
    if t in (T_ENUM, T_FLAGS):
        return SIZE.get(m.sub, 4)
    return ALIGN.get(t, 1)


class ClassDB:
    def __init__(self, classes: dict, structs: dict, signatures: dict | None = None,
                 enums: dict | None = None):
        self.classes = classes      # name -> Layout
        self.structs = structs      # id -> Layout
        self.signatures = signatures or {}
        self.enums = enums or {}    # ENUM_NAME -> value (None when ambiguous)

    # serialisation for the cache
    def to_json(self):
        def lay(l):
            return {"size": l.size, "align": l.align, "opaque": l.opaque,
                    "members": [[m.name, m.type, m.sub, m.offset, m.carray, m.flags, m.struct]
                                for m in l.members]}
        return {"format": FORMAT, "classes": {k: lay(v) for k, v in self.classes.items()},
                "structs": {k: lay(v) for k, v in self.structs.items()},
                "signatures": self.signatures, "enums": self.enums}

    @classmethod
    def from_json(cls, d):
        if d.get("format") != FORMAT:
            raise ValueError("stale layout cache")

        def lay(name, v):
            return Layout(name, v["size"], v["align"],
                          [Member(*m) for m in v["members"]], v.get("opaque", False))
        return cls({k: lay(k, v) for k, v in d["classes"].items()},
                   {k: lay(k, v) for k, v in d["structs"].items()}, d.get("signatures", {}),
                   d.get("enums", {}))


def build(exe_bytes: bytes, recipe: dict | None = None) -> ClassDB:
    """Assemble layouts for every class in the recipe from an executable."""
    recipe = recipe or json.loads(RECIPE.read_text())
    idx = index_subruns(scan_tables(exe_bytes))
    missing = []

    def table(fp, pick=0):
        hits = idx.get(fp)
        if not hits:
            missing.append(fp)
            return []
        return hits[min(pick, len(hits) - 1)]

    # structs first: id -> (fingerprint, pick, size override, opaque)
    raw_structs = {}
    for sid, spec in recipe["structs"].items():
        raw_structs[sid] = (table(spec["table"], spec.get("pick", 0)) if spec.get("table") else [], spec)
    # struct member -> struct id, by (owner, member) path
    paths = {tuple(k.split("|")): v for k, v in recipe["struct_paths"].items()}

    def mk_members(owner, ms):
        out = []
        for m in ms:
            sid = None
            if m["type"] == T_STRUCT or (m["type"] in (T_ARRAY, T_SIMPLEARRAY) and m["sub"] == T_STRUCT):
                sid = paths.get((owner, m["name"]))
            out.append(Member(m["name"], m["type"], m["sub"], m["offset"], m["carray"], m["flags"], sid))
        return out

    structs = {}
    pending = dict(raw_structs)
    for _ in range(8):                      # nested structs need their children first
        for sid, (ms, spec) in list(pending.items()):
            members = mk_members(sid, ms)
            if any(m.type == T_STRUCT and m.struct and m.struct not in structs for m in members):
                continue
            al = max([member_align(m, structs) for m in members] + [1])
            end = max([m.offset + member_size(m, structs) for m in members] + [0])
            size = spec.get("size") or (end + al - 1) // al * al
            structs[sid] = Layout(sid, size, spec.get("align") or al, members, spec.get("opaque", False))
            del pending[sid]
    for sid in pending:
        raise ValueError(f"struct {sid} could not be resolved")

    classes = {}

    def resolve(name):
        if name in classes:
            return classes[name]
        spec = recipe["classes"][name]
        members = []
        if spec.get("base"):
            members = list(resolve(spec["base"]).members)
        if spec.get("own"):
            members += mk_members(name, table(spec["own"], spec.get("pick", 0)))
        al = max([member_align(m, structs) for m in members] + [8 if spec.get("base") else 1])
        end = max([m.offset + member_size(m, structs) for m in members] + [0x10 if spec.get("base") else 0])
        size = spec.get("size") or (end + 15) // 16 * 16
        lay = Layout(name, size, max(al, 16 if spec.get("base") else al), members)
        classes[name] = lay
        return lay

    for name in recipe["classes"]:
        resolve(name)
    if missing:
        raise ValueError(f"{len(missing)} recipe tables not found in this executable "
                         "(unsupported game version?)")
    return ClassDB(classes, structs, recipe.get("signatures", {}), scan_enums(exe_bytes))


def load_db(exe_path=None, cache_dir=None) -> ClassDB:
    """Layouts from the cache, rebuilt from exe_path when needed."""
    cache = Path(cache_dir) / "hkx_layouts.json" if cache_dir else None
    if exe_path:
        exe_path = Path(exe_path)
        st = exe_path.stat()
        tag = f"{exe_path.name}|{st.st_size}|{st.st_mtime_ns}|{RECIPE.stat().st_mtime_ns}"
        if cache and cache.exists():
            try:
                d = json.loads(cache.read_text())
                if d.get("tag") == tag:
                    return ClassDB.from_json(d)
            except (ValueError, KeyError):
                pass
        db = build(exe_path.read_bytes())
        if cache:
            cache.parent.mkdir(parents=True, exist_ok=True)
            out = db.to_json()
            out["tag"] = tag
            cache.write_text(json.dumps(out))
        return db
    if cache and cache.exists():
        return ClassDB.from_json(json.loads(cache.read_text()))
    raise FileNotFoundError("Havok layouts need Fallout4.exe or CreationKit.exe (set the game folder)")
