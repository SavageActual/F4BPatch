"""User-facing options shared by the CLI and the UI."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

CONFLICT_POLICIES = {   # only used for a true clash: two mods, one field, two values
    "later": "Tiebreak: later mod in load order",
    "earlier": "Tiebreak: earlier mod in load order",
    "ask": "Ask me for each clash",
    "strict": "Stop if anything clashes",
}


@dataclass
class Options:
    # merge behaviour
    conflict_policy: str = "later"
    detect_moves: bool = True          # match nodes a mod moved to a new parent
    honour_reorder: bool = True        # apply list re-orderings made by mods
    prune_removed: bool = False        # drop events/variables a mod deleted, if unused
    only_conflicting: bool = True      # batch: only graphs touched by 2+ mods
    extra_event_fields: list = field(default_factory=list)
    extra_var_fields: list = field(default_factory=list)
    resolutions: dict = field(default_factory=dict)   # "graph::where" -> winning mod
    # output
    output_format: str = "hkx"         # hkx | xml
    write_report: bool = True
    export_patches: bool = False       # also write each mod's .f4bpatch.json
    keep_xml: bool = False             # keep merged .xml next to packed .hkx
    # tools / sources
    converter: str = "native"          # native (built in) | hkxpack
    game_dir: str = ""                 # Fallout 4 folder (Fallout4.exe gives Havok layouts)
    hkxpack: str = ""
    java: str = "java"
    ba2_filter: str = "\\behaviors\\;\\characters\\;project"
    cache_dir: str = ""

    @classmethod
    def from_dict(cls, d):
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in known})

    def to_dict(self):
        return asdict(self)


def settings_path() -> Path:
    base = os.environ.get("APPDATA") or os.path.join(Path.home(), ".config")
    return Path(base) / "f4bpatch" / "settings.json"


def load_settings() -> dict:
    p = settings_path()
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


def save_settings(d: dict):
    p = settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, indent=2))
