"""Read the enabled mods and their order from a Mod Organizer 2 profile."""
from __future__ import annotations

import configparser
from pathlib import Path

BEHAVIOUR_SUFFIXES = (".hkx", ".xml", ".f4bpatch.json")


def find_meshes(mod_dir: Path):
    for name in ("Meshes", "meshes", "MESHES"):
        if (mod_dir / name).is_dir():
            return mod_dir / name
    for p in mod_dir.iterdir() if mod_dir.is_dir() else []:
        if p.is_dir() and p.name.lower() == "meshes":
            return p
    return None


def has_behaviours(meshes: Path) -> int:
    n = 0
    for p in meshes.rglob("*"):
        low = p.name.lower()
        if p.is_file() and low.endswith(BEHAVIOUR_SUFFIXES) and \
                "animations" not in (s.lower() for s in p.relative_to(meshes).parts[:-1]):
            n += 1
    return n


def instance_paths(instance: Path):
    """Return (mods_dir, profiles_dir, overwrite_dir) for an MO2 instance folder."""
    mods, profiles, overwrite = instance / "mods", instance / "profiles", instance / "overwrite"
    ini = instance / "ModOrganizer.ini"
    if ini.exists():
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            cp.read(ini, encoding="utf-8")
            s = cp["Settings"] if "Settings" in cp else {}
            base = Path(s.get("base_directory", str(instance)).replace("\\\\", "\\")
                        .replace("%BASE_DIR%", str(instance)))
            mods = Path(s.get("mod_directory", str(base / "mods"))
                        .replace("%BASE_DIR%", str(base)))
            profiles = Path(s.get("profiles_directory", str(base / "profiles"))
                            .replace("%BASE_DIR%", str(base)))
            overwrite = Path(s.get("overwrite_directory", str(base / "overwrite"))
                             .replace("%BASE_DIR%", str(base)))
        except configparser.Error:
            pass
    return mods, profiles, overwrite


def list_profiles(instance: Path):
    _, profiles, _ = instance_paths(instance)
    return sorted(p.name for p in profiles.iterdir() if (p / "modlist.txt").exists()) \
        if profiles.is_dir() else []


def load_profile(instance: Path, profile: str, exclude=()):
    """Enabled mods that contain behaviour files, lowest priority first.

    modlist.txt lists the highest-priority mod first; '+' enabled, '-' disabled.
    Returns [(mod name, meshes folder, behaviour file count)].
    """
    mods_dir, profiles_dir, overwrite = instance_paths(instance)
    lines = (profiles_dir / profile / "modlist.txt").read_text(
        encoding="utf-8", errors="replace").splitlines()
    enabled = [ln[1:].strip() for ln in lines if ln.startswith("+")]
    out = []
    excl = {e.lower() for e in exclude}
    for name in reversed(enabled):
        if name.lower() in excl or name.endswith("_separator"):
            continue
        meshes = find_meshes(mods_dir / name)
        if meshes:
            n = has_behaviours(meshes)
            if n:
                out.append((name, meshes, n))
    ow = find_meshes(overwrite) if overwrite.is_dir() else None
    if ow and "overwrite" not in excl:
        n = has_behaviours(ow)
        if n:
            out.append(("Overwrite", ow, n))
    return out
