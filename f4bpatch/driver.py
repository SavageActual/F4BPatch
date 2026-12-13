"""File-level work: conversion, vanilla lookup, planning and running merges."""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import ba2, packfile, symbolic
from .merge import Merger, extract
from .options import Options
from .symbolic import from_symbolic, to_symbolic

PATCH_SUFFIX = ".f4bpatch.json"
# HKXPack (Dexesttp) writes <name>.xml beside <name>.hkx and vice versa.
UNPACK = '"{java}" -jar "{tool}" unpack "{src}"'
PACK = '"{java}" -jar "{tool}" pack "{src}"'
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def default_cache() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(Path.home(), ".cache")
    return Path(base) / "f4bpatch"


GAME_EXES = ("Fallout4.exe", "CreationKit.exe")


def find_game_exe(*candidates) -> Path | None:
    """Fallout4.exe / CreationKit.exe in a game folder, its Data folder, or a direct path."""
    for c in candidates:
        if not c:
            continue
        p = Path(c)
        if p.is_file() and p.suffix.lower() == ".exe":
            return p
        for folder in (p, p.parent):
            for exe in GAME_EXES:
                if (folder / exe).is_file():
                    return folder / exe
    return None


class Converter:
    """Loads and saves behaviour graphs (.hkx or .xml).

    backend 'native' reads/writes .hkx itself, with Havok class layouts taken from
    the user's Fallout4.exe (or CreationKit.exe); 'hkxpack' calls the external
    HKXPack jar instead. In native mode HKXPack, if set, is a fallback for any
    class the built-in layouts do not cover.
    """

    def __init__(self, opts: Options, game_hint=None):
        self.opts = opts
        self.backend = opts.converter or "native"
        self.tool, self.java = opts.hkxpack, opts.java or "java"
        self.cache = Path(opts.cache_dir) if opts.cache_dir else default_cache()
        self.exe = find_game_exe(opts.game_dir, game_hint)
        self._db = None

    # ---- native
    @property
    def db(self):
        if self._db is None:
            from .hkx import reflect
            if not self.exe:
                raise RuntimeError("the built-in converter needs your Fallout 4 game folder "
                                   "(Setup / --game) to read Havok class layouts from Fallout4.exe")
            self._db = reflect.load_db(self.exe, self.cache)
        return self._db

    def load(self, path: Path) -> packfile.Packfile:
        path = Path(path)
        if path.suffix.lower() == ".xml":
            return packfile.load(path)
        if self.backend == "native":
            from .hkx import binary
            try:
                return binary.read(path.read_bytes(), self.db)
            except binary.HkxError as e:
                if not self.tool:
                    raise RuntimeError(f"{path.name}: {e}") from e
        return packfile.load(self.to_xml(path))

    def save(self, pf: packfile.Packfile, dest: Path, keep_xml=False):
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.suffix.lower() == ".xml":
            packfile.save(pf, dest)
            return
        if keep_xml:
            packfile.save(pf, dest.with_suffix(".xml"))
        if self.backend == "native":
            from .hkx import binary
            try:
                dest.write_bytes(binary.write(pf, self.db))
                return
            except binary.HkxError as e:
                if not self.tool:
                    raise RuntimeError(f"{dest.name}: {e}") from e
        work = Path(tempfile.mkdtemp(prefix="f4bout_"))
        try:
            xml = work / (dest.stem + ".xml")
            packfile.save(pf, xml)
            self.to_hkx(xml, dest)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    # ---- HKXPack (external)
    def _run(self, template, src: Path, want: Path):
        if not self.tool:
            raise RuntimeError(f"{src.name}: HKXPack is not set (Setup / --hkxpack)")
        cmd = template.format(java=self.java, tool=self.tool, src=src)
        r = subprocess.run(shlex.split(cmd, posix=os.name != "nt"), capture_output=True,
                           text=True, creationflags=_NO_WINDOW)
        if r.returncode != 0 or not want.exists():
            raise RuntimeError(f"HKXPack failed on {src.name}:\n{r.stdout}\n{r.stderr}")
        return want

    def to_xml(self, path: Path) -> Path:
        path = Path(path)
        if path.suffix.lower() == ".xml":
            return path
        st = path.stat()
        h = hashlib.sha1(f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()
        cached = self.cache / "xml" / f"{h[:16]}_{path.stem}.xml"
        if cached.exists():
            return cached
        cached.parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="f4bunpack_"))
        try:
            tmp = work / path.name
            shutil.copy2(path, tmp)
            out = self._run(UNPACK, tmp, tmp.with_suffix(".xml"))
            shutil.move(str(out), cached)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return cached

    def to_hkx(self, xml: Path, dest: Path):
        work = Path(tempfile.mkdtemp(prefix="f4bpack_"))
        try:
            src = work / (dest.stem + ".xml")
            shutil.copy2(xml, src)
            out = self._run(PACK, src, src.with_suffix(".hkx"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(out), dest)
        finally:
            shutil.rmtree(work, ignore_errors=True)


# ------------------------------------------------------------------ discovery

def rel_key(path: Path, root: Path) -> str:
    rel = str(path.relative_to(root)).replace("\\", "/")
    low = rel.lower()
    if low.endswith(PATCH_SUFFIX):
        rel = rel[: -len(PATCH_SUFFIX)]
    else:
        rel = rel.rsplit(".", 1)[0]
    return rel.lower()


def index_folder(root: Path) -> dict:
    """{relative graph key: file} for .hkx/.xml graphs and .f4bpatch.json patches."""
    found = {}
    root = Path(root)
    if not root.is_dir():
        return found
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        low = p.name.lower()
        if not (low.endswith((".hkx", ".xml")) or low.endswith(PATCH_SUFFIX)):
            continue
        parts = [s.lower() for s in p.relative_to(root).parts[:-1]]
        if "animations" in parts or "_patches" in parts:
            continue                        # animation clips are not graphs
        found.setdefault(rel_key(p, root), p)
    return found


def resolve_vanilla(source: Path, opts: Options, log=print) -> Path:
    """A game Data folder (BA2s are read directly) or an already-extracted Meshes folder."""
    source = Path(source)
    if any(source.glob("*.ba2")):
        cache = (Path(opts.cache_dir) if opts.cache_dir else default_cache())
        tag = hashlib.sha1("|".join(f"{a.name}:{a.stat().st_size}:{a.stat().st_mtime_ns}"
                                    for a in ba2.game_archives(source)).encode()
                           + opts.ba2_filter.encode()).hexdigest()[:12]
        dest = cache / f"vanilla_{tag}"
        if not (dest / ".done").exists():
            log(f"Reading vanilla behaviours from the game archives in {source} ...")
            n = ba2.extract_behaviours(source, dest, opts.ba2_filter, log)
            (dest / ".done").write_text(str(n))
            log(f"{n} vanilla behaviour files cached")
        return dest
    if (source / "Meshes").is_dir() or (source / "meshes").is_dir():
        for m in ("Meshes", "meshes"):
            if (source / m).is_dir():
                return source / m
    return source


@dataclass
class GraphJob:
    rel: str
    base: Path
    sources: list            # [(label, path)] lowest priority first
    base_is_mod: bool = False


@dataclass
class Plan:
    jobs: list = field(default_factory=list)
    skipped: list = field(default_factory=list)


def plan(vanilla_meshes: Path, mods: list, opts: Options) -> Plan:
    """mods: [(label, meshes folder)] lowest priority first."""
    van = index_folder(vanilla_meshes)
    touched = {}
    for label, folder in mods:
        for rel, p in index_folder(folder).items():
            touched.setdefault(rel, []).append((label, p))
    out = Plan()
    for rel, srcs in sorted(touched.items()):
        if opts.only_conflicting and len(srcs) < 2:
            out.skipped.append((rel, srcs[0][0]))
            continue
        base = van.get(rel)
        if base is not None and base.name.lower().endswith(PATCH_SUFFIX):
            base = None
        if base is None:
            full = [s for s in srcs if not s[1].name.lower().endswith(PATCH_SUFFIX)]
            if not full:
                out.skipped.append((rel, "patch files but no vanilla graph"))
                continue
            first = full[0]
            out.jobs.append(GraphJob(rel, first[1], [s for s in srcs if s is not first], True))
        else:
            out.jobs.append(GraphJob(rel, base, srcs))
    return out


# ------------------------------------------------------------------ merging

def load_sym(path: Path, conv: Converter):
    return to_symbolic(conv.load(path))


def merge_job(job: GraphJob, out_dir: Path | None, opts: Options, conv: Converter,
              dry_run=False, out_file: Path | None = None) -> dict:
    symbolic.configure(opts.extra_event_fields, opts.extra_var_fields)
    base_pf = conv.load(job.base)
    base_sym = to_symbolic(base_pf)
    policy = "later" if opts.conflict_policy == "ask" else opts.conflict_policy
    m = Merger(base_sym, policy, opts.resolutions, job.rel,
               opts.honour_reorder, opts.prune_removed)
    warnings = [f"base: {w}" for w in base_sym.warnings]
    if job.base_is_mod:
        warnings.append("no vanilla graph found; the lowest-priority mod's copy is the base")
    patches = []
    for label, path in job.sources:
        if path.suffix.lower() == ".json":
            patch = json.loads(path.read_text())
        else:
            patch = extract(base_sym, load_sym(path, conv), label, opts.detect_moves)
        patches.append((label, patch))
        warnings += [f"{label}: {w}" for w in patch.get("warnings", [])]
        m.apply(patch, label)
    merged = m.result()
    unresolved = [c for c in m.conflicts if not c["resolved"]]
    rep = {"graph": job.rel, "base": str(job.base), "sources": [s for s, _ in job.sources],
           "conflicts": m.conflicts, "changes": m.log, "warnings": warnings, "output": None}
    if opts.conflict_policy == "strict" and unresolved:
        rep["error"] = f"{len(unresolved)} unresolved conflict(s); nothing written (strict)"
        return rep
    pf = from_symbolic(merged)
    rep["changes"] += pf.renumbered
    rep["warnings"] += pf.warnings
    if dry_run:
        return rep
    if out_file is not None:
        target = Path(out_file)
    else:   # keep the original file name's case
        target = out_dir / Path(job.rel).parent / (Path(job.base).name.split(".")[0]
                                                    + "." + opts.output_format)
    pf.classnames = getattr(base_pf, "classnames", [])
    pf.user_tag = getattr(base_pf, "user_tag", 0)
    conv.save(pf, target, keep_xml=opts.keep_xml)
    if opts.export_patches and out_dir is not None:
        for label, patch in patches:
            pp = out_dir / "_patches" / _safe(label) / (job.rel + PATCH_SUFFIX)
            pp.parent.mkdir(parents=True, exist_ok=True)
            pp.write_text(json.dumps(patch, indent=1))
    rep["output"] = str(target)
    return rep


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in " ._-" else "_" for c in name).strip() or "mod"


def run(vanilla_source: Path, mods: list, out_dir: Path, opts: Options, dry_run=False,
        log=print, progress=None, cancel=None) -> list:
    """Merge everything. mods: [(label, meshes folder)] lowest priority first."""
    conv = Converter(opts, game_hint=vanilla_source)
    if conv.backend == "native":
        if conv.exe:
            log(f"Built-in converter: Havok layouts from {conv.exe.name}")
        elif not opts.hkxpack:
            log("No game folder set: .hkx files can't be read (set the game folder or HKXPack)")
    vanilla = resolve_vanilla(vanilla_source, opts, log)
    pl = plan(vanilla, mods, opts)
    log(f"{len(pl.jobs)} behaviour graph(s) to merge, {len(pl.skipped)} touched by one mod only")
    reports = []
    for n, job in enumerate(pl.jobs):
        if cancel and cancel():
            log("Cancelled.")
            break
        if progress:
            progress(n, len(pl.jobs), job.rel)
        try:
            rep = merge_job(job, out_dir, opts, conv, dry_run)
        except Exception as e:  # report and carry on with the next graph
            rep = {"graph": job.rel, "error": f"{type(e).__name__}: {e}", "conflicts": [],
                   "changes": [], "warnings": [], "sources": [s for s, _ in job.sources]}
        reports.append(rep)
        log(summary_line(rep))
    if progress:
        progress(len(pl.jobs), len(pl.jobs), "")
    if not dry_run and opts.write_report:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "f4bpatch_report.json").write_text(json.dumps(reports, indent=2))
        (out_dir / "f4bpatch_report.txt").write_text(text_report(reports))
    return reports


def summary_line(rep):
    if rep.get("error"):
        return f"FAILED  {rep['graph']}: {rep['error']}"
    c = rep["conflicts"]
    unresolved = sum(not x["resolved"] for x in c)
    tag = "ok     " if not c else ("resolved" if not unresolved else "CONFLICT")
    return (f"{tag} {rep['graph']}  ({len(rep['sources'])} sources, "
            f"{len(rep['changes'])} changes, {len(c)} conflicts, {len(rep['warnings'])} warnings)")


def text_report(reports):
    lines = []
    for r in reports:
        lines.append(summary_line(r))
        for c in r.get("conflicts", []):
            lines.append(f"    conflict  {c['where']}: {c['winner']} wins over "
                         f"{', '.join(c['overridden'])}")
        for w in r.get("warnings", []):
            lines.append(f"    warning   {w}")
    return "\n".join(lines) + "\n"


def merge_files(base: Path, sources: list, out: Path, opts: Options | None = None,
                report: Path | None = None, dry_run=False) -> dict:
    """Merge one graph. sources: [(label, path)] lowest priority first."""
    opts = opts or Options(output_format=Path(out).suffix.lstrip(".").lower() or "xml")
    conv = Converter(opts, game_hint=base)
    rep = merge_job(GraphJob(Path(base).stem, Path(base), list(sources)), None, opts, conv,
                    dry_run, out_file=Path(out))
    if report:
        Path(report).write_text(json.dumps(rep, indent=2))
    return rep
