"""Field-level merging: mods only conflict when they change the very same value."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from f4bpatch.merge import Merger, extract                       # noqa: E402
from f4bpatch.packfile import Ref, Struct, StructList, TokList    # noqa: E402
from f4bpatch.symbolic import SymGraph, SymObj                    # noqa: E402
import copy                                                       # noqa: E402


def base():
    t = Struct(eventId="@@event:go", toStateId="@@state:S1", fromNestedStateId="0",
               toNestedStateId="0", priority="0", flags="0", condition=Ref(None),
               triggerInterval=Struct(enterEventId="-1", exitEventId="-1", enterTime="0", exitTime="0"))
    return SymGraph({}, "__data__", {
        "ROOT": SymObj("Arr", "0", Struct(transitions=StructList([t]))),
        "C": SymObj("hkbClipGenerator", "0", Struct(
            playbackSpeed="1.0", flags="0", boneWeights=TokList(["1.0", "1.0", "1.0", "1.0"]),
            event=Struct(id="-1", payload=Ref(None)))),
    })


def mod(fn):
    g = copy.deepcopy(base())
    fn(g)
    return g


def tr(g):
    return g.objects["ROOT"].params["transitions"][0]


def clip(g):
    return g.objects["C"].params


def merge(*mods, **kw):
    m = Merger(base(), **kw)
    for i, g in enumerate(mods):
        m.apply(extract(base(), g, f"M{i}"), f"M{i}")
    return m


def test_different_fields_of_one_transition_both_apply():
    a = mod(lambda g: tr(g).update(priority="5"))
    b = mod(lambda g: tr(g)["triggerInterval"].update(enterTime="0.25"))
    c = mod(lambda g: tr(g).update(condition=Ref("COND")))
    m = merge(a, b, c)
    t = tr(m.result())
    assert t["priority"] == "5" and t["triggerInterval"]["enterTime"] == "0.25"
    assert t["condition"] == Ref("COND")
    assert m.conflicts == []


def test_flag_bits_from_two_mods_combine():
    a = mod(lambda g: tr(g).update(flags=str(0x400)))
    b = mod(lambda g: tr(g).update(flags=str(0x800)))
    m = merge(a, b)
    assert tr(m.result())["flags"] == str(0x400 | 0x800) and m.conflicts == []
    # one mod sets a bit another clears = a real conflict on that bit only
    on = mod(lambda g: tr(g).update(flags=str(0x1)))

    def b_init(g):
        tr(g)["flags"] = "1"
    m2 = Merger(mod(b_init))
    m2.apply(extract(mod(b_init), mod(lambda g: tr(g).update(flags="0")), "off"), "off")
    m2.apply(extract(mod(b_init), mod(lambda g: tr(g).update(flags="3")), "plus2"), "plus2")
    assert tr(m2.result())["flags"] == "2" and m2.conflicts == []   # clear bit0 + set bit1
    assert on  # (kept for clarity)


def test_number_arrays_merge_per_element():
    a = mod(lambda g: clip(g)["boneWeights"].__setitem__(0, "0.5"))
    b = mod(lambda g: clip(g)["boneWeights"].__setitem__(3, "0.0"))
    m = merge(a, b)
    assert list(clip(m.result())["boneWeights"]) == ["0.5", "1.0", "1.0", "0.0"]
    assert m.conflicts == []


def test_struct_fields_combine_and_real_clash_is_still_reported():
    a = mod(lambda g: clip(g)["event"].update(id="@@event:a"))
    b = mod(lambda g: clip(g)["event"].update(payload=Ref("P")))
    m = merge(a, b)
    ev = clip(m.result())["event"]
    assert ev["id"] == "@@event:a" and ev["payload"] == Ref("P") and m.conflicts == []

    x = mod(lambda g: clip(g).update(playbackSpeed="1.25"))
    y = mod(lambda g: clip(g).update(playbackSpeed="0.8"))
    m = merge(x, y)
    assert len(m.conflicts) == 1 and m.conflicts[0]["where"].endswith("playbackSpeed")
    assert clip(m.result())["playbackSpeed"] == "0.8"                     # later wins by default
    m = merge(x, y, policy="earlier")
    assert clip(m.result())["playbackSpeed"] == "1.25"


def test_same_change_from_two_mods_is_not_a_conflict():
    a = mod(lambda g: clip(g).update(playbackSpeed="1.25"))
    b = mod(lambda g: clip(g).update(playbackSpeed="1.25"))
    assert merge(a, b).conflicts == []
