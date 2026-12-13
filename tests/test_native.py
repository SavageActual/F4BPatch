"""Tests for the built-in .hkx converter on real game data.

They need a Fallout 4 install (Fallout4.exe for Havok layouts, the Animations archive
for vanilla graphs) and are skipped without one: set F4B_GAME to the game folder.
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from f4bpatch import ba2                                     # noqa: E402
from f4bpatch.driver import merge_files, Converter           # noqa: E402
from f4bpatch.options import Options                         # noqa: E402

GAME = os.environ.get("F4B_GAME", "")
pytestmark = pytest.mark.skipif(
    not (GAME and Path(GAME, "Fallout4.exe").exists()
         and Path(GAME, "Data", "Fallout4 - Animations.ba2").exists()),
    reason="set F4B_GAME to a Fallout 4 folder to run native-converter tests")


@pytest.fixture(scope="module")
def vanilla(tmp_path_factory):
    out = tmp_path_factory.mktemp("vanilla")
    ba2.extract_behaviours(Path(GAME, "Data"), out, Options().ba2_filter, log=lambda *_: 0)
    return out


@pytest.fixture(scope="module")
def conv(tmp_path_factory):
    return Converter(Options(game_dir=GAME, cache_dir=str(tmp_path_factory.mktemp("cache"))))


def test_every_vanilla_graph_round_trips(vanilla, conv):
    from f4bpatch.hkx import binary
    files = sorted(vanilla.rglob("*.hkx"))
    assert len(files) > 500
    for f in files:
        b = f.read_bytes()
        assert binary.write(binary.read(b, conv.db), conv.db) == b, f


def test_merge_two_mods_of_raider_root_behavior(vanilla, conv, tmp_path):
    import realmods
    src = vanilla / "Actors/Character/Behaviors/RaiderRootBehavior.hkx"
    base = conv.load(src)
    a, sid_a = realmods.make_mod(base, "Dodge", "f4b_dodge", speed="1.5")
    b, sid_b = realmods.make_mod(base, "Roll", "f4b_roll", var="f4bRollSpeed", state_id=sid_a)
    assert sid_a == sid_b                                     # both mods picked the same id
    pa, pb = tmp_path / "A" / src.name, tmp_path / "B" / src.name
    conv.save(a, pa)
    conv.save(b, pb)

    out = tmp_path / "out" / src.name
    rep = merge_files(src, [("A", pa), ("B", pb)], out,
                      Options(game_dir=GAME, cache_dir=str(conv.cache), output_format="hkx"))
    assert not rep["conflicts"] and "error" not in rep, rep
    m = conv.load(out)
    sd = next(o for o in m.objects.values() if o.cls == "hkbBehaviorGraphStringData").params
    events, variables = list(sd["eventNames"]), list(sd["variableNames"])
    assert events[-2:] == ["f4b_dodge", "f4b_roll"] and variables[-1] == "f4bRollSpeed"
    by_name = {o.params.get("name"): o for o in m.objects.values()}
    dodge, roll = by_name["DodgeState"], by_name["RollState"]
    assert int(dodge.params["stateId"]) != int(roll.params["stateId"])
    # transitions in the first state point at the right states via the right events
    graph = next(o for o in m.objects.values() if o.cls == "hkbBehaviorGraph")
    sm = m.objects[graph.params["rootGenerator"].target]
    first = m.objects[sm.params["states"][0].target]
    trans = m.objects[first.params["transitions"].target].params["transitions"]
    got = {events[int(t["eventId"])]: int(t["toStateId"]) for t in trans
           if int(t["eventId"]) >= len(events) - 2}
    assert got == {"f4b_dodge": int(dodge.params["stateId"]),
                   "f4b_roll": int(roll.params["stateId"])}
    # Mod B's binding still targets its variable; Mod A's speed edit survived
    clip = m.objects[roll.params["generator"].target]
    bind = m.objects[clip.params["variableBindingSet"].target].params["bindings"][0]
    assert variables[int(bind["variableIndex"])] == "f4bRollSpeed"
    assert m.objects[dodge.params["generator"].target].params["playbackSpeed"] == "1.5"
    # vanilla content untouched: every vanilla event keeps its index
    vsd = next(o for o in base.objects.values() if o.cls == "hkbBehaviorGraphStringData").params
    assert events[:len(vsd["eventNames"])] == list(vsd["eventNames"])


def test_two_mods_editing_one_vanilla_transition_combine(vanilla, conv, tmp_path):
    import copy
    src = vanilla / "Actors/Character/Behaviors/RaiderRootBehavior.hkx"
    base = conv.load(src)
    arr_id = next(k for k, o in base.objects.items()
                  if o.cls == "hkbStateMachineTransitionInfoArray" and o.params["transitions"])

    def edit(fn):
        pf = copy.deepcopy(base)
        fn(pf.objects[arr_id].params["transitions"][0])
        return pf
    a = edit(lambda t: t.update(priority="7"))
    b = edit(lambda t: t.update(flags=str(int(t["flags"]) | 0x4000)))
    pa, pb = tmp_path / "A" / src.name, tmp_path / "B" / src.name
    conv.save(a, pa)
    conv.save(b, pb)
    out = tmp_path / "out" / src.name
    rep = merge_files(src, [("A", pa), ("B", pb)], out,
                      Options(game_dir=GAME, cache_dir=str(conv.cache), output_format="hkx"))
    assert rep["conflicts"] == [] and "error" not in rep
    m = conv.load(out)
    vt = base.objects[arr_id].params["transitions"][0]
    hits = [t for o in m.objects.values() if o.cls == "hkbStateMachineTransitionInfoArray"
            for t in o.params["transitions"]
            if t["eventId"] == vt["eventId"] and t["toStateId"] == vt["toStateId"]
            and t["priority"] == "7"]
    assert hits and int(hits[0]["flags"]) == int(vt["flags"]) | 0x4000
