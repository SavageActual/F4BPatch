"""Three-way diff and merge of symbolic behaviour graphs.

  extract(base, mod)            -> Patch   (what one mod changed relative to vanilla)
  Merger(base).apply(patch,...) -> merged  (patches applied in priority order)

Lists of object references (state machine states, blender children, selector
generators, modifier lists...) and keyed struct lists (transitions, bindings,
notify events...) are merged element-wise, so two mods that each add a state or a
transition both survive. Scalars that two mods set to different values are a
real conflict, settled by the conflict policy (later/earlier mod wins, stop) or by
an explicit per-conflict choice, and always reported. Re-orderings, deleted
table entries and nodes moved to a new parent are detected too.
"""
from __future__ import annotations

import copy
import json
from collections import Counter

from .packfile import Ref, Struct, StructList, StrList, TokList, map_refs
from .symbolic import SymGraph, SymObj

# Struct-list identity: which fields name "the same element" across versions.
IDENTITY = {
    "transitions": ("eventId", "toStateId", "toNestedStateId", "fromNestedStateId"),
    "bindings": ("memberPath",),
    "events": ("id",),
    "namedVariants": ("name",),
}


# ------------------------------------------------------------------ canonical JSON form

def canon(v):
    if isinstance(v, Ref):
        return {"$ref": v.target}
    if isinstance(v, TokList):
        return {"$tl": [canon(t) for t in v]}
    if isinstance(v, StrList):
        return {"$sl": list(v)}
    if isinstance(v, Struct):
        return {"$o": {k: canon(x) for k, x in v.items()}}
    if isinstance(v, StructList):
        return {"$ol": [canon(s) for s in v]}
    return v


def uncanon(c):
    if isinstance(c, dict):
        if "$ref" in c:
            return Ref(c["$ref"])
        if "$tl" in c:
            return TokList(uncanon(t) for t in c["$tl"])
        if "$sl" in c:
            return StrList(c["$sl"])
        if "$o" in c:
            return Struct((k, uncanon(x)) for k, x in c["$o"].items())
        if "$ol" in c:
            return StructList(uncanon(s) for s in c["$ol"])
    if isinstance(c, list):
        return [uncanon(x) for x in c]
    return c


def same(a, b):
    return json.dumps(canon(a), sort_keys=True) == json.dumps(canon(b), sort_keys=True)


def _ident_list(lst, pname):
    fields = IDENTITY.get(pname)
    out, n = [], Counter()
    for item in lst:
        if isinstance(item, Ref):
            base = f"r:{item.target}"
        elif isinstance(item, Struct) and fields:
            base = json.dumps([canon(item.get(f)) for f in fields])
        else:
            base = json.dumps(canon(item), sort_keys=True)
        n[base] += 1
        out.append(base if n[base] == 1 else f"{base}#{n[base]}")
    return out


def _list_merge_ok(bv, mv):
    """Element-wise merge for struct lists and pure reference lists; 'set' otherwise."""
    if isinstance(mv, StructList) and (isinstance(bv, StructList) or bv == TokList()):
        return True
    if isinstance(bv, StructList) and mv == TokList():
        return True                     # every element removed
    if isinstance(bv, (TokList, StructList)) and isinstance(mv, (TokList, StructList)):
        items = list(bv) + list(mv)
        if not isinstance(mv, TokList) or not items:
            return False
        if isinstance(bv, StructList) and bv:
            return False
        return all(isinstance(t, Ref) for t in items)
    return False


# ------------------------------------------------------------------ moved nodes

def _named(o):
    n = o.params.get("name")
    return n if isinstance(n, str) and n else None


def _map_strings(v, fn):
    if isinstance(v, str):
        return fn(v)
    if isinstance(v, TokList):
        return TokList(t if isinstance(t, Ref) else fn(t) for t in v)
    if isinstance(v, Struct):
        return Struct((k, _map_strings(x, fn)) for k, x in v.items())
    if isinstance(v, StructList):
        return StructList(_map_strings(s, fn) for s in v)
    return v


def reconcile_moves(base: SymGraph, mod: SymGraph) -> list:
    """Re-key named nodes that a mod moved under a different parent.

    A named node whose vanilla key is missing from the mod, and whose class+name
    appears exactly once among the mod's new keys, is the same node moved. It (and
    everything keyed beneath it) takes its vanilla key so the edit diffs cleanly.
    """
    missing = {}
    for k, o in base.objects.items():
        if k not in mod.objects and _named(o):
            missing.setdefault((o.cls, _named(o)), []).append(k)
    new_by_name = {}
    for k, o in mod.objects.items():
        if k not in base.objects and _named(o):
            new_by_name.setdefault((o.cls, _named(o)), []).append(k)
    renames = {}
    for ident, ks in new_by_name.items():
        if len(ks) == 1 and len(missing.get(ident, [])) == 1:
            renames[ks[0]] = missing[ident][0]
    if not renames:
        return []
    olds = sorted(renames, key=len, reverse=True)

    def rk(k):
        for p in olds:
            if k == p or k.startswith(p + ">") or k.startswith(p + "/"):
                return renames[p] + k[len(p):]
        return k

    newmap = {k: rk(k) for k in mod.objects}
    seen = Counter(newmap.values())
    for k, nk in list(newmap.items()):          # never let a re-key collide
        if seen[nk] > 1 and nk != k:
            newmap[k] = k
    mod.objects = {newmap[k]: o for k, o in mod.objects.items()}

    def fix_str(s):
        if s.startswith("@@state:"):
            return "@@state:" + newmap.get(s[8:], s[8:])
        return s

    for o in mod.objects.values():
        o.params = map_refs(o.params, lambda t: newmap.get(t, t) if t else t)
        o.params = _map_strings(o.params, fix_str)
    return [f"moved node matched: {o} -> {n}" for o, n in renames.items()]


# ------------------------------------------------------------------ extract

def _diff_list(b, m, pname):
    bi, mi = _ident_list(b, pname), _ident_list(m, pname)
    bset, mset = set(bi), set(mi)
    bmap = dict(zip(bi, b))
    ops = {"remove": [i for i in bi if i not in mset], "insert": [], "modify": [],
           "order": None}
    for idx, (i, item) in enumerate(zip(mi, m)):
        if i not in bset:
            ops["insert"].append([mi[idx - 1] if idx else None, i, canon(item)])
        elif not same(bmap[i], item):
            ops["modify"].append([i, _diff_value(bmap[i], item, pname)])
    kept_in_mod = [i for i in mi if i in bset]
    if kept_in_mod != [i for i in bi if i in mset]:
        ops["order"] = kept_in_mod          # mod re-ordered vanilla elements
    if not any(ops.values()):
        return None
    ops["kind"] = "structs" if StructList in (type(b), type(m)) else "refs"
    return ops


def _is_int(v):
    if not isinstance(v, str):
        return False
    try:
        int(v)
        return True
    except ValueError:
        return False


def _diff_value(bv, mv, p):
    """Smallest change that turns bv into mv, field by field:
       list ops for lists, per-field for structs, per-bit for *flags, per-element
       for number arrays, and a plain 'set' only for a single leaf value."""
    if bv is not None and same(bv, mv):
        return None
    if _list_merge_ok(bv, mv):
        ops = _diff_list(bv, mv, p)
        return {"list": ops} if ops else None
    if isinstance(mv, Struct) and (isinstance(bv, Struct) or bv is None):
        bv = bv if isinstance(bv, Struct) else Struct()
        fields = {}
        for k, v in mv.items():
            c = _diff_value(bv.get(k), v, k)
            if c:
                fields[k] = c
        return {"fields": fields} if fields else None
    if "flags" in p.lower() and _is_int(bv) and _is_int(mv):
        b, m = int(bv), int(mv)
        return {"bits": [m & ~b, b & ~m]}
    if isinstance(bv, TokList) and isinstance(mv, TokList) and len(bv) == len(mv) and \
            not any(isinstance(x, Ref) for x in list(bv) + list(mv)):
        return {"elems": {str(i): canon(y) for i, (x, y) in enumerate(zip(bv, mv))
                          if not same(x, y)}}
    return {"set": canon(mv)}


def _diff_params(bp, mp):
    changes = {}
    for p, mv in mp.items():
        c = _diff_value(bp.get(p), mv, p)
        if c:
            changes[p] = c
    return changes


def _diff_table(bt, mt):
    out = {}
    for name, rec in mt.items():
        if name not in bt:
            out[name] = {"add": {k: canon(v) for k, v in rec.items()}}
        else:
            ch = {k: c for k, v in rec.items() if (c := _diff_value(bt[name].get(k), v, k))}
            if ch:
                out[name] = {"delta": ch}
    for name in bt:
        if name not in mt:
            out[name] = {"remove": True}
    return out


def extract(base: SymGraph, mod: SymGraph, name: str = "mod", detect_moves=True) -> dict:
    mod = copy.deepcopy(mod)
    notes = reconcile_moves(base, mod) if detect_moves else []
    patch = {"format": "f4bpatch/2", "name": name, "objects": {}, "tables": {},
             "warnings": list(mod.warnings), "notes": notes}
    for key, mo in mod.objects.items():
        bo = base.objects.get(key)
        if bo is None or bo.cls != mo.cls:
            patch["objects"][key] = {"new": {"cls": mo.cls, "sig": mo.sig,
                                             "params": canon(mo.params)}}
        else:
            ch = _diff_params(bo.params, mo.params)
            if ch:
                patch["objects"][key] = {"params": ch}
    for t in set(mod.tables) | set(base.tables):
        d = _diff_table(base.tables.get(t, {}), mod.tables.get(t, {}))
        if d:
            patch["tables"][t] = d
    return patch


# ------------------------------------------------------------------ apply

class ConflictError(RuntimeError):
    pass


class Merger:
    """Apply patches in priority order (lowest first).

    policy:      'later' | 'earlier' | 'ask' | 'strict'  ('ask' behaves as 'later'
                 unless a resolution is supplied; 'strict' is enforced by the caller)
    resolutions: {"<graph>::<where>": "<mod label>"} — explicit per-conflict winners
    """

    def __init__(self, base: SymGraph, policy="later", resolutions=None, graph="",
                 honour_reorder=True, prune_removed=False):
        self.base = base
        self.g = copy.deepcopy(base)
        self.policy, self.graph = policy, graph
        self.resolutions = resolutions or {}
        self.honour_reorder, self.prune_removed = honour_reorder, prune_removed
        self._conflicts = {}
        self.log = []
        self._owner = {}
        self._removed = {}

    @property
    def conflicts(self):
        return list(self._conflicts.values())

    def _claim(self, where, mod, value, desc) -> bool:
        """Record that `mod` sets `where`; return whether its value should be applied."""
        val = json.dumps(value, sort_keys=True)
        prev = self._owner.get(where)
        if not prev or prev[0] == mod or prev[1] == val:
            self._owner[where] = (mod, val)
            return True
        chosen = self.resolutions.get(f"{self.graph}::{desc}")
        if chosen in (mod, prev[0]):
            apply = chosen == mod
        else:
            chosen = None
            apply = self.policy != "earlier"
        c = self._conflicts.setdefault(desc, {"graph": self.graph, "where": desc,
                                              "mods": [prev[0]], "values": {prev[0]: prev[1]}})
        if mod not in c["mods"]:
            c["mods"].append(mod)
        c["values"][mod] = val
        if apply:
            self._owner[where] = (mod, val)
        c["winner"] = self._owner[where][0]
        c["overridden"] = [m for m in c["mods"] if m != c["winner"]]
        c["resolved"] = bool(chosen)
        return apply

    def _record(self, where, value, mod):
        """Mark every leaf of a newly added value as owned by mod."""
        if isinstance(value, dict) and "$o" in value:
            for k, v in value["$o"].items():
                self._record(where + (k,), v, mod)
        self._owner[where] = (mod, json.dumps(value, sort_keys=True))

    def _apply_change(self, holder, name, c, where, desc, mod, base_holder=None):
        """Apply one change (from _diff_value) to holder[name], claiming only the leaves
        it actually touches, so edits to different fields never conflict."""
        if not isinstance(c, dict) or not ({"set", "fields", "bits", "elems", "list"} & set(c)):
            c = {"set": c}                     # older patch files: a whole value
        cur = holder.get(name)
        base_val = base_holder.get(name) if isinstance(base_holder, dict) else None
        if "set" in c:
            if self._claim(where, mod, c["set"], desc):
                holder[name] = uncanon(c["set"])
        elif "fields" in c:
            if not isinstance(cur, Struct):
                cur = Struct()
                holder[name] = cur
            for k, cc in c["fields"].items():
                self._apply_change(cur, k, cc, where + (k,), f"{desc}.{k}", mod,
                                   base_val if isinstance(base_val, Struct) else None)
        elif "bits" in c:
            add, clear = c["bits"]
            val = int(cur) if _is_int(cur) else 0
            for b in range(64):
                bit = 1 << b
                if (add | clear) & bit:
                    on = bool(add & bit)
                    if self._claim(where + (f"bit{b}",), mod, on, f"{desc} bit {b}"):
                        val = (val | bit) if on else (val & ~bit)
            holder[name] = str(val)
        elif "elems" in c:
            cur = TokList(cur) if isinstance(cur, TokList) else TokList()
            for i, v in c["elems"].items():
                i = int(i)
                if i < len(cur) and self._claim(where + (i,), mod, v, f"{desc}[{i}]"):
                    cur[i] = uncanon(v)
            holder[name] = cur
        else:
            self._apply_list(holder, name, c["list"], mod, where, desc, base_val)

    def _apply_list(self, holder, p, ops, mod, where, desc, base_list):
        cur = holder.get(p)
        if not isinstance(cur, (TokList, StructList)):
            cur = TokList()
        cur = (StructList if ops["kind"] == "structs" else TokList)(cur)
        base_ids = set(_ident_list(base_list, p)) if isinstance(base_list, (TokList, StructList)) else set()
        base_items = dict(zip(_ident_list(base_list, p), base_list)) if base_ids else {}

        ids = _ident_list(cur, p)
        rm = set(ops["remove"])
        keep = [(i, x) for i, x in zip(ids, cur) if i not in rm]
        for i, c in ops["modify"]:
            for n, (j, x) in enumerate(keep):
                if j != i:
                    continue
                box = {"_": x}
                self._apply_change(box, "_", c, where + (i,), f"{desc}[{i}]", mod,
                                   {"_": base_items.get(i)})
                keep[n] = (j, box["_"])
        order = ops.get("order")
        if order and self.honour_reorder and \
                self._claim(where + ("@order",), mod, order, f"{desc} (order)"):
            rank = {i: n for n, i in enumerate(order)}
            slots = [n for n, (j, _) in enumerate(keep) if j in rank]
            items = sorted((keep[n] for n in slots), key=lambda e: rank[e[0]])
            for n, e in zip(slots, items):
                keep[n] = e
            self.log.append(f"{mod}: re-ordered {desc}")
        for anchor, i, c in ops["insert"]:
            if any(j == i for j, _ in keep):
                continue                       # an earlier mod already added it
            pos = 0 if anchor is None else next(
                (n + 1 for n, (j, _) in enumerate(keep) if j == anchor), len(keep))
            while pos < len(keep) and keep[pos][0] not in base_ids and keep[pos][0] != i:
                pos += 1                       # keep earlier mods' additions first
            keep.insert(pos, (i, uncanon(c)))
            self._record(where + (i,), c, mod)
            self.log.append(f"{mod}: + {desc}")
        holder[p] = type(cur)(x for _, x in keep)

    def apply(self, patch: dict, mod: str | None = None):
        mod = mod or patch.get("name", "mod")
        self.log += [f"{mod}: {n}" for n in patch.get("notes", [])]
        for key, ch in patch["objects"].items():
            if "new" in ch:
                n = ch["new"]
                if key not in self.g.objects or self.g.objects[key].cls != n["cls"]:
                    if key in self.base.objects:
                        self.log.append(f"{mod}: replaced {key} with a {n['cls']}")
                    self.g.objects[key] = SymObj(n["cls"], n["sig"], uncanon(n["params"]))
                    for p, v in n["params"]["$o"].items():
                        self._record((key, p), v, mod)
                    self.log.append(f"{mod}: added {key}")
                else:                          # two mods add the same object: merge it
                    cur_params = self.g.objects[key].params
                    for p, v in n["params"]["$o"].items():
                        val = uncanon(v)
                        cur = cur_params.get(p)
                        if isinstance(val, (TokList, StructList)) and _list_merge_ok(type(val)(), val):
                            c = {"list": _diff_list(type(val)(), val, p)} if len(val) else None
                        else:
                            c = _diff_value(None, val, p)
                            if c and "bits" not in c and not isinstance(val, Struct):
                                c = {"set": v}
                        if c:
                            self._apply_change(cur_params, p, c, (key, p), f"{key}.{p}", mod, {})
                continue
            if key not in self.g.objects:
                self.log.append(f"{mod}: edits to {key} skipped (object removed earlier)")
                continue
            base_obj = self.base.objects.get(key)
            for p, c in ch["params"].items():
                self._apply_change(self.g.objects[key].params, p, c, (key, p), f"{key}.{p}", mod,
                                   base_obj.params if base_obj else None)
        for t, entries in patch.get("tables", {}).items():
            table = self.g.tables.setdefault(t, {})
            for name, c in entries.items():
                if c.get("remove"):
                    self._removed.setdefault(t, {})[name] = mod
                elif "add" in c and name not in table:
                    table[name] = {k: uncanon(v) for k, v in c["add"].items()}
                    self.log.append(f"{mod}: new {t[:-1]} '{name}'")
                    for k, v in c["add"].items():
                        self._record((t, name, k), v, mod)
                elif "delta" in c:
                    rec = table.setdefault(name, {})
                    base_rec = self.base.tables.get(t, {}).get(name, {})
                    for k, cc in c["delta"].items():
                        self._apply_change(rec, k, cc, (t, name, k), f"{t}['{name}'].{k}", mod,
                                           base_rec)
                elif "add" in c:                   # two mods add the same event/variable
                    rec = table[name]
                    for k, v in c["add"].items():
                        cc = _diff_value(None, uncanon(v), k)
                        if cc and "bits" not in cc and "fields" not in cc:
                            cc = {"set": v}
                        if cc:
                            self._apply_change(rec, k, cc, (t, name, k), f"{t}['{name}'].{k}", mod, {})
                else:
                    for k, v in c.get("change", c.get("add", {})).items():
                        if self._claim((t, name, k), mod, v, f"{t}['{name}'].{k}"):
                            table.setdefault(name, {})[k] = uncanon(v)
        return self

    def _prune(self):
        used = set()

        def scan(s):
            if s.startswith("@@"):
                used.add(s)
            return s

        for o in self.g.objects.values():
            _map_strings(o.params, scan)
        prefix = {"events": "@@event:", "vars": "@@var:", "cprops": "@@cprop:"}
        for t, names in self._removed.items():
            for name, mod in names.items():
                if name not in self.g.tables.get(t, {}):
                    continue
                if t in prefix and prefix[t] + name in used:
                    self.log.append(f"{mod}: kept {t[:-1]} '{name}' (still referenced)")
                    continue
                del self.g.tables[t][name]
                self.log.append(f"{mod}: removed unused {t[:-1]} '{name}'")

    def result(self) -> SymGraph:
        if self.prune_removed:
            self._prune()
        return self.g
