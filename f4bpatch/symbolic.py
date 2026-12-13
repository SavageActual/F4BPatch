"""Convert a Packfile into an index-free, ID-free "symbolic graph" and back.

Why: two mods that each edit the same vanilla behaviour will (a) renumber every
object (#0091, #0092 ...) when repacked, (b) append their new events/variables
at the same index, and (c) often pick the same new stateId. None of those numbers
can be merged directly. The symbolic graph replaces all three with stable names:

  object ids   -> keys   "<parent key>>hkbClipGenerator:IdleClip" (named objects)
                          or "<parent key>/<param path>[<name or index>]"
  event index  -> "@@event:<eventName>"
  variable idx -> "@@var:<variableName>"
  char-prop    -> "@@cprop:<propertyName>"
  stateId refs -> "@@state:<state object key>"

and moves the behaviour's string/data tables into named records.
"""
from __future__ import annotations

import copy
import re
import sys
from collections import Counter
from dataclasses import dataclass, field

from .packfile import (HkObj, Packfile, Ref, Struct, StructList, StrList, TokList,
                       iter_refs, map_refs)

sys.setrecursionlimit(max(sys.getrecursionlimit(), 20000))

TABLE = "@@table"          # placeholder for params whose content lives in SymGraph.tables
ROOT = "ROOT"

EVENT_FIELDS = {"eventId", "returnToPreviousStateEventId", "randomTransitionEventId",
                "transitionToNextHigherStateEventId", "transitionToNextLowerStateEventId",
                "assignmentEventIndex", "activateEventId", "deactivateEventId"}
VAR_FIELDS = {"syncVariableIndex", "assignmentVariableIndex"}
# Any other field whose name ends in EventId/EventIndex or VariableIndex is treated as an
# index too, so behaviour classes not listed above (BS* classes, newer hkb modifiers) work.
EVENT_RE = re.compile(r"(?i)event(id|index)$")
VAR_RE = re.compile(r"(?i)variable(id|index)$")
NOT_INDEX = {"bitIndex", "indexOfBindingToEnable"}
_EXTRA = {"events": set(), "vars": set()}


def configure(extra_event_fields=(), extra_var_fields=()):
    """Add field names (from the UI / settings) that hold event or variable indices."""
    _EXTRA["events"] = {f.strip() for f in extra_event_fields if f and f.strip()}
    _EXTRA["vars"] = {f.strip() for f in extra_var_fields if f and f.strip()}


def _field_kind(s, f):
    if f in NOT_INDEX:
        return None
    if "bindingType" in s and f == "variableIndex":
        return None                      # handled with the binding type below
    if f in EVENT_FIELDS or f in _EXTRA["events"] or EVENT_RE.search(f):
        return "events"
    if f in VAR_FIELDS or f in _EXTRA["vars"] or VAR_RE.search(f):
        return "vars"
    return None


QUAD_TYPES = {"VARIABLE_TYPE_VECTOR3", "VARIABLE_TYPE_VECTOR4", "VARIABLE_TYPE_QUATERNION",
              "6", "7", "8"}
PTR_TYPES = {"VARIABLE_TYPE_POINTER", "5"}
VAR_BINDING = {"BINDING_TYPE_VARIABLE", "0"}
PROP_BINDING = {"BINDING_TYPE_CHARACTER_PROPERTY", "1"}


@dataclass
class SymObj:
    cls: str
    sig: str
    params: Struct


@dataclass
class SymGraph:
    attrs: dict
    section: str
    objects: dict                      # key -> SymObj
    tables: dict = field(default_factory=dict)  # 'events'|'vars'|'attrs'|'cprops' -> {name: record}
    warnings: list = field(default_factory=list)

    @property
    def is_behavior(self):
        return bool(self.tables)


def _name(o: HkObj):
    n = o.params.get("name")
    return n if isinstance(n, str) and n else None


# ------------------------------------------------------------------ keying

def assign_keys(pf: Packfile, warnings: list) -> dict:
    """DFS from the top-level object, giving each object a key that survives repacking."""
    keys, used = {}, Counter()
    objs = pf.objects

    def named_descendant(oid, depth=2):
        o = objs.get(oid)
        if not o:
            return None
        if _name(o):
            return _name(o)
        if depth:
            for _, _, r in iter_refs(o.params):
                if r.target in objs:
                    n = named_descendant(r.target, depth - 1)
                    if n:
                        return n
        return None

    def unique(k):
        used[k] += 1
        return k if used[k] == 1 else f"{k}~{used[k]}"

    def visit(oid, key):
        keys[oid] = key
        o = objs[oid]
        refs = list(iter_refs(o.params))
        # discriminators for array members: prefer a name over a position
        disc_used = Counter()
        for path, idx, r in refs:
            child = r.target
            if child is None or child in keys or child not in objs:
                if child is not None and child not in objs:
                    warnings.append(f"{key}.{path}: dangling reference {child}")
                continue
            c = objs[child]
            if _name(c):
                # scoped by the parent: names like "Idle" repeat across state machines
                ckey = unique(f"{key}>{c.cls}:{_name(c)}")
            else:
                seg = path
                if idx is not None:
                    d = named_descendant(child)
                    d = f"@{d}" if d else str(idx)
                    disc_used[(path, d)] += 1
                    if disc_used[(path, d)] > 1:
                        d += f"~{disc_used[(path, d)]}"
                    seg = f"{path}[{d}]"
                ckey = unique(f"{key}/{seg}")
            visit(child, ckey)

    visit(pf.top, ROOT)
    for oid in objs:
        if oid not in keys:
            warnings.append(f"unreachable object {oid} ({objs[oid].cls}) dropped")
    return keys


# ------------------------------------------------------------------ tables

def _first(objects, cls):
    for k, o in objects.items():
        if o.cls == cls:
            return k, o
    return None, None


def _extract_tables(g: SymGraph):
    _, sd = _first(g.objects, "hkbBehaviorGraphStringData")
    _, gd = _first(g.objects, "hkbBehaviorGraphData")
    if not sd or not gd:
        return
    vs_ref = gd.params.get("variableInitialValues")
    vs = g.objects.get(vs_ref.target) if isinstance(vs_ref, Ref) else None

    def par(lst, i, default=None):
        return copy.deepcopy(lst[i]) if lst is not None and i < len(lst) else default

    t = {}
    names = sd.params.get("eventNames", StrList())
    infos = gd.params.get("eventInfos")
    t["events"] = {n: {"info": par(infos, i)} for i, n in enumerate(names)}

    names = sd.params.get("variableNames", StrList())
    infos, bounds = gd.params.get("variableInfos"), gd.params.get("variableBounds")
    words = vs.params.get("wordVariableValues") if vs else None
    quads = vs.params.get("quadVariableValues") if vs else None
    variants = vs.params.get("variantVariableValues") if vs else None
    rec = {}
    for i, n in enumerate(names):
        info = par(infos, i)
        typ = info.get("type") if isinstance(info, Struct) else None
        word = par(words, i)
        r = {"info": info, "bound": par(bounds, i), "word": word, "quad": None, "variant": None}
        if word is not None and typ in QUAD_TYPES | PTR_TYPES:
            try:
                j = int(word.get("value", "0"))
            except ValueError:
                j = -1
            if typ in QUAD_TYPES:
                r["quad"] = par(quads, j)
            else:
                r["variant"] = par(variants, j)
            r["word"] = Struct(value="@@slot")
        rec[n] = r
    t["vars"] = rec

    names = sd.params.get("attributeNames", StrList())
    t["attrs"] = {n: {"default": par(gd.params.get("attributeDefaults"), i)}
                  for i, n in enumerate(names)}
    names = sd.params.get("characterPropertyNames", StrList())
    t["cprops"] = {n: {"info": par(gd.params.get("characterPropertyInfos"), i)}
                   for i, n in enumerate(names)}

    for p in ("eventNames", "variableNames", "attributeNames", "characterPropertyNames"):
        if p in sd.params:
            sd.params[p] = TABLE
    for p in ("eventInfos", "variableInfos", "variableBounds", "attributeDefaults",
              "characterPropertyInfos"):
        if p in gd.params:
            gd.params[p] = TABLE
    if vs:
        for p in ("wordVariableValues", "quadVariableValues", "variantVariableValues"):
            if p in vs.params:
                vs.params[p] = TABLE
    g.tables = t


# ------------------------------------------------------------------ index symbols

def _walk_structs(v, fn):
    """Call fn(struct) on every Struct inside value v (depth first)."""
    if isinstance(v, Struct):
        fn(v)
        for x in v.values():
            _walk_structs(x, fn)
    elif isinstance(v, StructList):
        for s in v:
            _walk_structs(s, fn)


def _symbolize_indices(g: SymGraph, to_sym: bool):
    """to_sym=True: numbers -> '@@kind:name'. False: the reverse (tables must be final)."""
    order = {k: list(g.tables.get(k, {})) for k in ("events", "vars", "cprops")}
    index = {k: {n: i for i, n in enumerate(v)} for k, v in order.items()}
    kinds = {"events": "event", "vars": "var", "cprops": "cprop"}

    def conv(s, field_, table, where):
        v = s.get(field_)
        if not isinstance(v, str):
            return
        if to_sym:
            try:
                i = int(v)
            except ValueError:
                return
            if i < 0:
                return
            if i >= len(order[table]):
                g.warnings.append(f"{where}.{field_}: index {i} outside {table} table")
                return
            s[field_] = f"@@{kinds[table]}:{order[table][i]}"
        elif v.startswith("@@"):
            kind, _, name = v[2:].partition(":")
            table = {"event": "events", "var": "vars", "cprop": "cprops"}.get(kind)
            if table is None:
                return
            if name not in index[table]:
                g.warnings.append(f"{where}.{field_}: unknown {kind} '{name}', set to -1")
                s[field_] = "-1"
            else:
                s[field_] = str(index[table][name])

    for key, o in g.objects.items():
        def fix(s, key=key, o=o):
            for f in list(s):
                kind = _field_kind(s, f)
                if kind:
                    conv(s, f, kind, key)
            if "id" in s and "payload" in s:            # hkbEventProperty
                conv(s, "id", "events", key)
            if "variableIndex" in s and "bindingType" in s:   # hkbVariableBindingSet binding
                bt = s.get("bindingType")
                if bt in VAR_BINDING:
                    conv(s, "variableIndex", "vars", key)
                elif bt in PROP_BINDING:
                    conv(s, "variableIndex", "cprops", key)
        _walk_structs(o.params, fix)


def _state_maps(g: SymGraph):
    """Return {sm_key: {stateId: state_key}}, {transition_array_key: (sm_key, from_state_key)}."""
    sms, owners = {}, {}
    for k, o in g.objects.items():
        if o.cls != "hkbStateMachine":
            continue
        m = {}
        for r in o.params.get("states", []):
            if isinstance(r, Ref) and r.target in g.objects:
                st = g.objects[r.target]
                m.setdefault(st.params.get("stateId"), r.target)
                tr = st.params.get("transitions")
                if isinstance(tr, Ref) and tr.target:
                    owners.setdefault(tr.target, (k, r.target))
        sms[k] = m
        wt = o.params.get("wildcardTransitions")
        if isinstance(wt, Ref) and wt.target:
            owners.setdefault(wt.target, (k, None))
    return sms, owners


def _nested_sm(g, state_key):
    st = g.objects.get(state_key)
    gen = st.params.get("generator") if st else None
    if isinstance(gen, Ref) and gen.target in g.objects and \
            g.objects[gen.target].cls == "hkbStateMachine":
        return gen.target
    return None


def _symbolize_states(g: SymGraph, to_sym: bool):
    sms, owners = _state_maps(g)

    def conv(s, f, sm):
        v = s.get(f)
        if sm is None or not isinstance(v, str):
            return None
        if to_sym:
            st = sms.get(sm, {}).get(v)
            if st:
                s[f] = f"@@state:{st}"
            return st
        if v.startswith("@@state:"):
            st = v[len("@@state:"):]
            if st in g.objects:
                s[f] = g.objects[st].params.get("stateId", "0")
            else:
                g.warnings.append(f"{sm}.{f}: target state {st} missing, set to 0")
                s[f] = "0"
            return st
        return None

    for k, o in g.objects.items():
        if o.cls == "hkbStateMachine":
            conv(o.params, "startStateId", k)
    for tkey, (sm, from_state) in owners.items():
        arr = g.objects[tkey].params.get("transitions")
        if not isinstance(arr, StructList):
            continue
        for t in arr:
            target = conv(t, "toStateId", sm)
            if target:
                conv(t, "toNestedStateId", _nested_sm(g, target))
            if from_state:
                conv(t, "fromNestedStateId", _nested_sm(g, from_state))


def renumber_states(g: SymGraph):
    """Give every state in each state machine a unique stateId (first come keeps its id)."""
    changes = []
    for k, o in g.objects.items():
        if o.cls != "hkbStateMachine":
            continue
        seen, states = set(), []
        for r in o.params.get("states", []):
            if isinstance(r, Ref) and r.target in g.objects:
                states.append(r.target)
        ids = []
        for s in states:
            try:
                ids.append(int(g.objects[s].params.get("stateId", "0")))
            except ValueError:
                ids.append(0)
        nxt = max(ids, default=-1) + 1
        for s, i in zip(states, ids):
            if i in seen:
                g.objects[s].params["stateId"] = str(nxt)
                changes.append(f"{k}: state {s} renumbered {i} -> {nxt}")
                seen.add(nxt)
                nxt += 1
            else:
                seen.add(i)
    return changes


# ------------------------------------------------------------------ public API

def to_symbolic(pf: Packfile) -> SymGraph:
    warnings = []
    keys = assign_keys(pf, warnings)
    objects = {}
    for oid, key in keys.items():
        o = pf.objects[oid]
        params = map_refs(o.params, lambda t: keys.get(t) if t is not None else None)
        objects[key] = SymObj(o.cls, o.sig, params)
    attrs = {k: v for k, v in pf.attrs.items() if k != "toplevelobject"}
    g = SymGraph(attrs, pf.section, objects, warnings=warnings)
    _extract_tables(g)
    if g.is_behavior:
        _symbolize_indices(g, True)
    _symbolize_states(g, True)
    return g


def _restore_tables(g: SymGraph):
    _, sd = _first(g.objects, "hkbBehaviorGraphStringData")
    _, gd = _first(g.objects, "hkbBehaviorGraphData")
    t = g.tables
    vs_ref = gd.params.get("variableInitialValues")
    vs = g.objects.get(vs_ref.target) if isinstance(vs_ref, Ref) else None

    def put(obj, p, val):
        if obj is not None and obj.params.get(p) == TABLE:
            obj.params[p] = val

    def col(recs, f, default):
        return [r.get(f) if r.get(f) is not None else copy.deepcopy(default) for r in recs]

    ev = list(t["events"].values())
    put(sd, "eventNames", StrList(t["events"]))
    put(gd, "eventInfos", StructList(col(ev, "info", Struct(flags="0"))))

    vr = list(t["vars"].values())
    put(sd, "variableNames", StrList(t["vars"]))
    put(gd, "variableInfos", StructList(col(vr, "info", Struct())))
    last = max((i for i, r in enumerate(vr) if r.get("bound") is not None), default=-1)
    proto = next((r["bound"] for r in vr if r.get("bound") is not None), None)

    def zero_like(v):
        if isinstance(v, Struct):
            return Struct((k, zero_like(x)) for k, x in v.items())
        return "0"
    put(gd, "variableBounds", StructList(
        copy.deepcopy(r["bound"]) if r.get("bound") is not None else zero_like(proto)
        for r in vr[:last + 1]))
    words, quads, variants = StructList(), TokList(), TokList()
    for r in vr:
        w = copy.deepcopy(r.get("word")) or Struct(value="0")
        if r.get("quad") is not None:
            w["value"] = str(len(quads))
            quads.append(r["quad"])
        elif r.get("variant") is not None:
            w["value"] = str(len(variants))
            variants.append(r["variant"])
        elif w.get("value") == "@@slot":
            w["value"] = "0"
        words.append(w)
    put(vs, "wordVariableValues", words)
    put(vs, "quadVariableValues", quads)
    put(vs, "variantVariableValues", variants)

    put(sd, "attributeNames", StrList(t["attrs"]))
    put(gd, "attributeDefaults", TokList(r["default"] or "0" for r in t["attrs"].values()))
    put(sd, "characterPropertyNames", StrList(t["cprops"]))
    put(gd, "characterPropertyInfos",
        StructList(col(list(t["cprops"].values()), "info", Struct())))


def from_symbolic(g: SymGraph, first_id: int = 1) -> Packfile:
    """Materialise a symbolic graph (it is copied, not modified) into a Packfile."""
    g = copy.deepcopy(g)
    state_log = renumber_states(g)
    _symbolize_states(g, False)
    if g.is_behavior:
        _restore_tables(g)
        _symbolize_indices(g, False)

    # garbage-collect and number objects in DFS pre-order from the root
    order, seen = [], set()

    def visit(k):
        if k in seen or k not in g.objects:
            return
        seen.add(k)
        order.append(k)
        for _, _, r in iter_refs(g.objects[k].params):
            if r.target is not None:
                visit(r.target)

    visit(ROOT)
    ids = {k: f"#{i + first_id:04d}" for i, k in enumerate(order)}

    def remap(t):
        if t is None:
            return None
        if t not in ids:
            g.warnings.append(f"reference to missing object '{t}' written as null")
            return None
        return ids[t]

    objects = {}
    for k in order:
        o = g.objects[k]
        objects[ids[k]] = HkObj(ids[k], o.cls, o.sig, map_refs(o.params, remap))
    attrs = dict(g.attrs)
    attrs["toplevelobject"] = ids[ROOT]
    pf = Packfile(attrs, objects, g.section)
    pf.warnings = g.warnings          # type: ignore[attr-defined]
    pf.renumbered = state_log         # type: ignore[attr-defined]
    return pf
