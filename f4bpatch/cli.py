r"""f4bpatch command line (the desktop UI is F4BPatch.exe).

  merge   --base VANILLA --mod A [--mod B | --patch P.f4bpatch.json ...] -o OUT
  run     --vanilla (GAME_DATA | VANILLA_MESHES) (--mods M1 M2 ... | --mo2 INSTANCE --profile P)
          -o OUT_MESHES
  extract --base VANILLA --mod A -o A.f4bpatch.json
  ba2     --data GAME_DATA -o FOLDER           (pull vanilla behaviours out of the archives)
  unpack  FILE.hkx|FOLDER [-o OUT]              (.hkx -> .xml, built-in converter)
  pack    FILE.xml|FOLDER [-o OUT]              (.xml -> .hkx, built-in converter)
  check   FILE                                  (round-trip + table summary)

.hkx files are read and written by the built-in converter, which takes Havok's class
layouts from your own Fallout4.exe: pass --game "C:\...\Fallout 4" (or the Data folder).

Mods are listed lowest priority first, like the left pane of Mod Organizer 2.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import ba2, mo2
from .driver import Converter, load_sym, merge_files, run, text_report
from .merge import extract
from .options import CONFLICT_POLICIES, Options
from .symbolic import from_symbolic, to_symbolic


class _Ordered(argparse.Action):
    def __call__(self, parser, ns, values, option_string=None):
        lst = getattr(ns, "sources", None) or []
        lst.append(Path(values))
        ns.sources = lst


def _tools(g):
    g.add_argument("--game", default="", help="Fallout 4 folder or Data folder (built-in converter)")
    g.add_argument("--converter", choices=["native", "hkxpack"], default="native")
    g.add_argument("--hkxpack", default="", help="hkxpack-cli.jar (only for --converter hkxpack "
                                                 "or as a fallback)")
    g.add_argument("--java", default="java")
    g.add_argument("--cache", default="", help="cache folder")


def _common(p):
    g = p.add_argument_group("options")
    _tools(g)
    g.add_argument("--policy", choices=list(CONFLICT_POLICIES), default="later",
                   help="conflict policy (default: later mod wins)")
    g.add_argument("--resolve", action="append", default=[], metavar="GRAPH::WHERE=MOD",
                   help="force the winner of one conflict (repeatable)")
    g.add_argument("--resolutions", type=Path, help="JSON file of {conflict: mod}")
    g.add_argument("--no-moves", action="store_true", help="don't match moved nodes")
    g.add_argument("--no-reorder", action="store_true", help="ignore list re-orderings")
    g.add_argument("--prune", action="store_true",
                   help="remove events/variables that a mod deleted, if nothing uses them")
    g.add_argument("--event-field", action="append", default=[],
                   help="extra field name holding an event index (repeatable)")
    g.add_argument("--var-field", action="append", default=[],
                   help="extra field name holding a variable index (repeatable)")
    g.add_argument("--keep-xml", action="store_true")
    g.add_argument("--dry-run", action="store_true", help="analyse only, write nothing")


def _opts(a, **kw) -> Options:
    res = {}
    if getattr(a, "resolutions", None):
        res.update(json.loads(a.resolutions.read_text()))
    for r in getattr(a, "resolve", []):
        k, _, v = r.rpartition("=")
        res[k] = v
    return Options(conflict_policy=a.policy, detect_moves=not a.no_moves,
                   honour_reorder=not a.no_reorder, prune_removed=a.prune,
                   extra_event_fields=a.event_field, extra_var_fields=a.var_field,
                   resolutions=res, hkxpack=a.hkxpack, java=a.java, keep_xml=a.keep_xml,
                   game_dir=a.game, converter=a.converter, cache_dir=a.cache, **kw)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="f4bpatch", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("merge", help="merge one behaviour graph")
    m.add_argument("--base", required=True, type=Path)
    m.add_argument("--mod", action=_Ordered, dest="sources")
    m.add_argument("--patch", action=_Ordered, dest="sources")
    m.add_argument("-o", "--out", required=True, type=Path)
    m.add_argument("--report", type=Path)
    _common(m)

    r = sub.add_parser("run", help="merge every graph two or more mods touch")
    r.add_argument("--vanilla", required=True, type=Path,
                   help="game Data folder (archives read directly) or extracted Meshes")
    r.add_argument("--mods", nargs="+", type=Path, default=[],
                   help="each mod's Meshes folder, lowest priority first")
    r.add_argument("--mo2", type=Path, help="Mod Organizer 2 instance folder")
    r.add_argument("--profile", help="MO2 profile name")
    r.add_argument("-o", "--out", required=True, type=Path)
    r.add_argument("--xml", action="store_true", help="write .xml instead of .hkx")
    r.add_argument("--all", action="store_true", help="also rewrite single-mod graphs")
    r.add_argument("--export-patches", action="store_true")
    _common(r)

    e = sub.add_parser("extract", help="write one mod's changes as a patch file")
    e.add_argument("--base", required=True, type=Path)
    e.add_argument("--mod", required=True, type=Path)
    e.add_argument("-o", "--out", required=True, type=Path)
    _common(e)

    b = sub.add_parser("ba2", help="extract vanilla behaviours from the game archives")
    b.add_argument("--data", required=True, type=Path)
    b.add_argument("-o", "--out", required=True, type=Path)
    b.add_argument("--filter", default=Options().ba2_filter)

    for name, hlp in (("unpack", ".hkx -> .xml"), ("pack", ".xml -> .hkx")):
        u = sub.add_parser(name, help=hlp)
        u.add_argument("src", type=Path, help="a file or a folder (searched recursively)")
        u.add_argument("-o", "--out", type=Path, help="output file or folder")
        _tools(u.add_argument_group("options"))

    c = sub.add_parser("check", help="parse, round-trip and summarise one graph")
    c.add_argument("file", type=Path)
    _tools(c.add_argument_group("options"))

    a = ap.parse_args(argv)

    if a.cmd == "merge":
        if not a.sources:
            ap.error("give at least one --mod or --patch")
        opts = _opts(a, output_format=a.out.suffix.lstrip(".").lower() or "xml")
        srcs = [(p.parent.name + "/" + p.name, p) for p in a.sources]
        rep = merge_files(a.base, srcs, a.out, opts, a.report, a.dry_run)
        print(text_report([rep]), end="")
        return 2 if rep.get("error") else 0

    if a.cmd == "run":
        mods = [(p.parent.name or p.name, p) for p in a.mods]
        if a.mo2:
            if not a.profile:
                ap.error(f"--profile is required; profiles: {mo2.list_profiles(a.mo2)}")
            mods += [(n, p) for n, p, _ in mo2.load_profile(a.mo2, a.profile,
                                                             exclude=[a.out.parent.name])]
        if not mods:
            ap.error("no mods given (--mods or --mo2/--profile)")
        opts = _opts(a, output_format="xml" if a.xml else "hkx", only_conflicting=not a.all,
                     export_patches=a.export_patches)
        reps = run(a.vanilla, mods, a.out, opts, a.dry_run)
        return 1 if any(x.get("error") for x in reps) else 0

    if a.cmd == "extract":
        opts = _opts(a)
        conv = Converter(opts)
        patch = extract(load_sym(a.base, conv), load_sym(a.mod, conv), a.mod.name,
                        opts.detect_moves)
        a.out.write_text(json.dumps(patch, indent=1))
        print(f"{a.out}: {len(patch['objects'])} object edits, "
              f"{sum(len(t) for t in patch['tables'].values())} table entries")
        return 0

    if a.cmd == "ba2":
        n = ba2.extract_behaviours(a.data, a.out, a.filter)
        print(f"{n} files extracted to {a.out}")
        return 0

    if a.cmd in ("unpack", "pack"):
        conv = Converter(Options(hkxpack=a.hkxpack, java=a.java, game_dir=a.game,
                                 converter=a.converter, cache_dir=a.cache), game_hint=a.src)
        src_ext, dst_ext = (".hkx", ".xml") if a.cmd == "unpack" else (".xml", ".hkx")
        if a.src.is_dir():
            files = [p for p in a.src.rglob("*") if p.suffix.lower() == src_ext]
            out_root = a.out or a.src
            pairs = [(p, out_root / p.relative_to(a.src).with_suffix(dst_ext)) for p in files]
        else:
            pairs = [(a.src, a.out or a.src.with_suffix(dst_ext))]
        failed = 0
        for src, dst in pairs:
            try:
                conv.save(conv.load(src), dst)
                print(f"{src} -> {dst}")
            except Exception as e:  # keep going over a folder
                failed += 1
                print(f"FAILED {src}: {e}")
        print(f"{len(pairs) - failed} converted, {failed} failed")
        return 1 if failed else 0

    if a.cmd == "check":
        conv = Converter(Options(hkxpack=a.hkxpack, java=a.java, game_dir=a.game,
                                 converter=a.converter, cache_dir=a.cache), game_hint=a.file)
        pf0 = conv.load(a.file)
        g = to_symbolic(pf0)
        pf = from_symbolic(g)
        print(f"{a.file}: {len(g.objects)} objects")
        for t, recs in g.tables.items():
            print(f"  {t}: {len(recs)}")
        if a.file.suffix.lower() == ".hkx" and conv.backend == "native" and conv.exe:
            from .hkx import binary
            pf.classnames, pf.user_tag = getattr(pf0, "classnames", []), getattr(pf0, "user_tag", 0)
            same = binary.write(pf, conv.db) == a.file.read_bytes()
            print(f"  rebuilt byte-for-byte: {'yes' if same else 'no (content preserved, layout differs)'}")
        for w in g.warnings + pf.warnings:
            print(f"  warning: {w}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
