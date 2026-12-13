"""Havok binary packfile container (hk_2014.1.0-r1, 64-bit little-endian layout).

This layer knows nothing about classes: it splits a file into its class-name
table, its data section and the three fix-up tables that say where pointers are.

  header (0x40)   magic 57E0E057 10C0C010, userTag, version 11, layout 8/1/0/1,
                  numSections, contents section/offset, classname section/offset,
                  contentsVersion[16] "hk_2014.1.0-r1\\0\\xff", flags, maxPredicate,
                  predicateArraySizePlusPadding
  section (0x40)  name[19]+0xFF, absoluteDataStart, then 6 offsets relative to it:
                  localFixups, globalFixups, virtualFixups, exports, imports, end;
                  16 bytes of 0xFF
  local fixup     (src, dst)               pointer inside the section -> same section
  global fixup    (src, dstSection, dst)   pointer -> object (or data) in a section
  virtual fixup   (objOffset, nameSection, nameOffset)   object start + its class
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

MAGIC = bytes.fromhex("57e0e05710c0c010")
VERSION_2014 = b"hk_2014.1.0-r1"


@dataclass
class Section:
    name: str
    data: bytes
    local: dict = field(default_factory=dict)     # src -> dst
    glob: dict = field(default_factory=dict)      # src -> (section index, dst)
    virtual: list = field(default_factory=list)   # [(offset, class name)]


@dataclass
class Container:
    user_tag: int
    version: str
    sections: list
    classes: dict          # class name -> signature
    contents: tuple        # (section index, offset) of the top-level object
    max_predicate: int = 0x15
    name_offsets: dict = field(default_factory=dict)   # class name -> offset

    @property
    def data(self) -> Section:
        return next(s for s in self.sections if s.name == "__data__")


def _u32s(b, off, n):
    return struct.unpack_from(f"<{n}I", b, off)


def read(blob: bytes) -> Container:
    if blob[:8] != MAGIC:
        raise ValueError("not a Havok packfile (bad magic)")
    user_tag, ver = struct.unpack_from("<II", blob, 8)
    layout = blob[0x10:0x14]
    if layout != b"\x08\x01\x00\x01":
        raise ValueError(f"unsupported layout {layout.hex()} (need 64-bit little-endian)")
    nsec, csec, coff, cnsec, cnoff = struct.unpack_from("<5i", blob, 0x14)
    version = blob[0x28:0x38].split(b"\0")[0].decode("ascii")
    if not version.startswith("hk_2014"):
        raise ValueError(f"unsupported Havok version {version} (Fallout 4 uses {VERSION_2014.decode()})")
    flags, max_pred, pred_size = struct.unpack_from("<Ihh", blob, 0x38)
    hdr_end = 0x40 + max(pred_size, 0)
    sections = []
    for i in range(nsec):
        h = hdr_end + 0x40 * i
        name = blob[h:h + 19].split(b"\0")[0].decode("ascii")
        start, lo, go, vo, eo, io, end = _u32s(blob, h + 20, 7)
        sec = Section(name, blob[start:start + lo])
        for k in range(lo, go - 7, 8):
            src, dst = _u32s(blob, start + k, 2)
            if src != 0xFFFFFFFF:
                sec.local[src] = dst
        for k in range(go, vo - 11, 12):
            src, s, dst = _u32s(blob, start + k, 3)
            if src != 0xFFFFFFFF:
                sec.glob[src] = (s, dst)
        sec._virtual_raw = [_u32s(blob, start + k, 3) for k in range(vo, eo - 11, 12)]
        sections.append(sec)
    names = {}
    classes = {}
    cn = sections[cnsec]
    p = 0
    while p + 5 <= len(cn.data):
        sig = struct.unpack_from("<I", cn.data, p)[0]
        if sig == 0xFFFFFFFF or cn.data[p + 4] != 0x09:
            break
        e = cn.data.index(b"\0", p + 5)
        nm = cn.data[p + 5:e].decode("ascii")
        names[p + 5] = nm
        classes[nm] = sig
        p = e + 1
    for sec in sections:
        for off, s, noff in sec._virtual_raw:
            if off != 0xFFFFFFFF:
                sec.virtual.append((off, names[noff]))
        del sec._virtual_raw
    return Container(user_tag, version, sections, classes, (csec, coff), max_pred,
                     {v: k for k, v in names.items()})


def _pad(b: bytearray, align=16, fill=b"\xff"):
    while len(b) % align:
        b += fill


def write(c: Container) -> bytes:
    """Serialise sections (classnames, types, data) with their fix-ups."""
    out = bytearray()
    out += MAGIC
    out += struct.pack("<II", c.user_tag, 11)
    out += b"\x08\x01\x00\x01"
    cn_index = next(i for i, s in enumerate(c.sections) if s.name == "__classnames__")
    top_cls = next((nm for off, nm in c.sections[c.contents[0]].virtual if off == c.contents[1]), None)
    cn_off = c.name_offsets.get(top_cls, 0x4B)
    out += struct.pack("<5i", len(c.sections), c.contents[0], c.contents[1], cn_index, cn_off)
    out += c.version.encode("ascii").ljust(15, b"\0") + b"\xff"
    out += struct.pack("<Ihh", 0, c.max_predicate, 0)
    hdr_at = len(out)
    out += b"\0" * (0x40 * len(c.sections))
    for i, s in enumerate(c.sections):
        start = len(out)
        out += s.data
        _pad(out, 16, b"\xff" if s.name == "__classnames__" else b"\0")
        lo = len(out) - start
        for src, dst in s.local.items():
            out += struct.pack("<II", src, dst)
        _pad(out, 16)
        go = len(out) - start
        for src, (sec, dst) in s.glob.items():
            out += struct.pack("<III", src, sec, dst)
        _pad(out, 16)
        vo = len(out) - start
        for off, nm in s.virtual:
            out += struct.pack("<III", off, cn_index, c.name_offsets[nm])
        _pad(out, 16)
        eo = len(out) - start
        h = hdr_at + 0x40 * i
        name = s.name.encode("ascii").ljust(19, b"\0") + b"\xff"
        out[h:h + 0x40] = name + struct.pack("<7I", start, lo, go, vo, eo, eo, eo) + b"\xff" * 16
    return bytes(out)


def classnames_section(classes: dict) -> tuple:
    """Build a __classnames__ section; returns (Section, {name: offset of name})."""
    b = bytearray()
    offs = {}
    for nm, sig in classes.items():
        b += struct.pack("<I", sig) + b"\x09"
        offs[nm] = len(b)
        b += nm.encode("ascii") + b"\0"
    return Section("__classnames__", bytes(b)), offs
