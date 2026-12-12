"""Minimal reader for Fallout 4 general ('GNRL') BA2 archives.

Used to pull vanilla behaviour graphs straight out of the game's archives, so the
user does not have to extract them by hand. Supports archive versions 1 (original
game) and 7/8 (next-gen update), which share the GNRL layout.

Layout: header  'BTDX' u32 version, 'GNRL', u32 fileCount, u64 nameTableOffset
        entries u32 nameHash, char[4] ext, u32 dirHash, u32 flags, u64 offset,
                u32 packedSize (0 = stored), u32 size, u32 0xBAADF00D
        names   u16 length + bytes, one per entry, at nameTableOffset
"""
from __future__ import annotations

import fnmatch
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

HEADER = struct.Struct("<4sI4sIQ")
ENTRY = struct.Struct("<I4sIIQIII")


@dataclass
class Entry:
    name: str
    offset: int
    packed: int
    size: int


def read_index(path) -> list[Entry]:
    with open(path, "rb") as f:
        magic, version, kind, count, names_at = HEADER.unpack(f.read(HEADER.size))
        if magic != b"BTDX":
            raise ValueError(f"{path}: not a BA2 archive")
        if kind != b"GNRL":
            return []                         # texture archives hold no behaviours
        if version not in (1, 7, 8):
            raise ValueError(f"{path}: unsupported BA2 version {version}")
        raw = [ENTRY.unpack(f.read(ENTRY.size)) for _ in range(count)]
        f.seek(names_at)
        names = []
        for _ in range(count):
            (n,) = struct.unpack("<H", f.read(2))
            names.append(f.read(n).decode("cp1252", "replace"))
    return [Entry(nm, e[4], e[5], e[6]) for nm, e in zip(names, raw)]


def read_file(path, entry: Entry) -> bytes:
    with open(path, "rb") as f:
        f.seek(entry.offset)
        if entry.packed:
            return zlib.decompress(f.read(entry.packed))
        return f.read(entry.size)


def matches(name: str, patterns: str) -> bool:
    """patterns: ';'-separated substrings or globs, matched case-insensitively."""
    n = name.lower().replace("/", "\\")
    if not n.endswith(".hkx") or "\\animations\\" in n:
        return False
    for p in filter(None, (x.strip().lower() for x in patterns.split(";"))):
        if any(c in p for c in "*?[") and fnmatch.fnmatch(n, p):
            return True
        if p in n:
            return True
    return False


def game_archives(data_dir: Path) -> list[Path]:
    """Official archives in load order: base game first, then DLC (later overrides)."""
    data_dir = Path(data_dir)
    base = sorted(data_dir.glob("Fallout4 - *.ba2"))
    dlc_order = ["DLCRobot", "DLCworkshop01", "DLCCoast", "DLCworkshop02",
                 "DLCworkshop03", "DLCNukaWorld", "DLCUltraHighResolution"]
    dlc = []
    for name in dlc_order:
        dlc += sorted(data_dir.glob(f"{name} - *.ba2"))
    return base + dlc


def extract_behaviours(data_dir, dest, patterns, log=print) -> int:
    """Extract matching .hkx from the game archives into dest (Meshes-relative tree)."""
    dest = Path(dest)
    count = 0
    for arc in game_archives(Path(data_dir)):
        try:
            idx = read_index(arc)
        except (OSError, ValueError, struct.error) as e:
            log(f"skipped {arc.name}: {e}")
            continue
        hits = [e for e in idx if matches(e.name, patterns)]
        if hits:
            log(f"{arc.name}: {len(hits)} behaviour files")
        for e in hits:
            rel = e.name.replace("\\", "/")
            if rel.lower().startswith("meshes/"):
                rel = rel[7:]
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(read_file(arc, e))
            count += 1
    return count


def write_archive(path, files: dict, compress=True):
    """Write a GNRL BA2 (used by the tests). files: {archive path: bytes}."""
    names = list(files)
    blobs = [zlib.compress(files[n]) if compress else files[n] for n in names]
    offset = HEADER.size + ENTRY.size * len(names)
    entries = []
    for n, b in zip(names, blobs):
        ext = (n.rsplit(".", 1)[-1].encode() + b"\0\0\0\0")[:4]
        entries.append(ENTRY.pack(0, ext, 0, 0, offset, len(b) if compress else 0,
                                  len(files[n]), 0xBAADF00D))
        offset += len(b)
    with open(path, "wb") as f:
        f.write(HEADER.pack(b"BTDX", 1, b"GNRL", len(names), offset))
        f.write(b"".join(entries))
        f.write(b"".join(blobs))
        for n in names:
            raw = n.encode("cp1252")
            f.write(struct.pack("<H", len(raw)) + raw)
