import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from f4bpatch import packfile                       # noqa: E402
from f4bpatch.cli import main                        # noqa: E402
from f4bpatch.driver import merge_files              # noqa: E402
from f4bpatch.merge import extract, Merger, canon    # noqa: E402
from f4bpatch.symbolic import from_symbolic, to_symbolic  # noqa: E402
import fixtures as fx                                # noqa: E402


@pytest.fixture
def files(tmp_path):
    out = {}
    for name, spec in (("base", fx.BASE), ("a", fx.MOD_A), ("b", fx.MOD_B)):
        d = tmp_path / name
        d.mkdir()
        p = d / "TestBehavior.xml"
        p.write_text(fx.build(**spec))
        out[name] = p
    return out


def by_class(pf, cls):
    return [o for o in pf.objects.values() if o.cls == cls]


def by_name(pf, name):
    return next(o for o in pf.objects.values() if o.params.get("name") == name)


def tables(pf):
    sd = by_class(pf, "hkbBehaviorGraphStringData")[0].params
    return list(sd["eventNames"]), list(sd["variableNames"])


def transitions_of(pf, state_name):
    st = by_name(pf, state_name)
    arr = pf.objects[st.params["transitions"].target].params["transitions"]
    ev, _ = tables(pf)
    return sorted((ev[int(t["eventId"])], int(t["toStateId"])) for t in arr)


def state_id(pf, name):
    return int(by_name(pf, name).params["stateId"])


def test_roundtrip_is_lossless(files):
    pf = packfile.load(files["base"])
    again = from_symbolic(to_symbolic(pf))
    # same content after symbolising and re-materialising (ids may differ)
    assert json.dumps(canon(to_symbolic(again).objects["ROOT"].params)) == \
        json.dumps(canon(to_symbolic(pf).objects["ROOT"].params))
    assert tables(again) == tables(pf)
    assert transitions_of(again, "Idle") == [("walkStart", 1)]
    assert not again.warnings


def test_merge_two_mods_both_survive(files, tmp_path):
    out = tmp_path / "out" / "TestBehavior.xml"
    rep = merge_files(files["base"], [("A", files["a"]), ("B", files["b"])], out)
    pf = packfile.load(out)

    events, variables = tables(pf)
    assert events == ["walkStart", "walkStop", "dodge", "roll"]   # vanilla order kept
    assert variables == ["Speed", "RollSpeed"]

    states = [pf.objects[r.target].params["name"]
              for r in by_name(pf, "RootSM").params["states"]]
    assert states == ["Idle", "Walk", "Dodge", "Roll"]
    assert state_id(pf, "Dodge") == 2
    assert state_id(pf, "Roll") == 3                                # collision resolved

    # every transition still points at the state its author meant
    assert transitions_of(pf, "Idle") == [("dodge", 2), ("roll", 3), ("walkStart", 1)]
    sm = by_name(pf, "RootSM")
    wild = pf.objects[sm.params["wildcardTransitions"].target].params["transitions"]
    assert [(events[int(t["eventId"])], int(t["toStateId"])) for t in wild] == [("roll", 3)]

    # Mod B's binding was written against index 1 in its own file; still RollSpeed
    roll = by_name(pf, "RollClip")
    b = pf.objects[roll.params["variableBindingSet"].target].params["bindings"][0]
    assert variables[int(b["variableIndex"])] == "RollSpeed"

    # Mod A's scalar edit applied, no conflicts, value-set arrays resized
    assert by_name(pf, "IdleClip").params["playbackSpeed"] == "1.250000"
    vs = by_class(pf, "hkbVariableValueSet")[0].params
    assert len(vs["wordVariableValues"]) == 2
    gd = by_class(pf, "hkbBehaviorGraphData")[0].params
    assert len(gd["eventInfos"]) == 4 and len(gd["variableInfos"]) == 2
    assert rep["conflicts"] == [] and rep["warnings"] == []


def test_order_independent_content(files, tmp_path):
    o1, o2 = tmp_path / "ab.xml", tmp_path / "ba.xml"
    merge_files(files["base"], [("A", files["a"]), ("B", files["b"])], o1)
    merge_files(files["base"], [("B", files["b"]), ("A", files["a"])], o2)
    p1, p2 = packfile.load(o1), packfile.load(o2)
    assert sorted(tables(p1)[0]) == sorted(tables(p2)[0])
    for pf in (p1, p2):
        ev = tables(pf)[0]
        idle = dict((e, s) for e, s in transitions_of(pf, "Idle"))
        assert idle["dodge"] == state_id(pf, "Dodge")
        assert idle["roll"] == state_id(pf, "Roll")


def test_scalar_conflict_reported_later_wins(files, tmp_path):
    spec = dict(fx.MOD_B, clip_speed={"IdleClip": "0.800000"})
    pb = tmp_path / "b2" / "TestBehavior.xml"
    pb.parent.mkdir()
    pb.write_text(fx.build(**spec))
    out = tmp_path / "c.xml"
    rep = merge_files(files["base"], [("A", files["a"]), ("B", pb)], out)
    assert by_name(packfile.load(out), "IdleClip").params["playbackSpeed"] == "0.800000"
    assert len(rep["conflicts"]) == 1
    c = rep["conflicts"][0]
    assert c["winner"] == "B" and c["overridden"] == ["A"] and "playbackSpeed" in c["where"]


def test_patch_json_equivalent_to_full_file(files, tmp_path):
    base = to_symbolic(packfile.load(files["base"]))
    patch = extract(base, to_symbolic(packfile.load(files["b"])), "B")
    pj = tmp_path / "B.json"
    pj.write_text(json.dumps(patch))
    o1, o2 = tmp_path / "f.xml", tmp_path / "j.xml"
    merge_files(files["base"], [("A", files["a"]), ("B", files["b"])], o1)
    merge_files(files["base"], [("A", files["a"]), ("B", pj)], o2)
    assert o1.read_text() == o2.read_text()


def test_mod_removing_a_transition(files, tmp_path):
    spec = dict(fx.BASE)
    spec["states"] = [dict(name="Idle", id=0, clip="IdleClip", transitions=[]),
                      fx.BASE["states"][1]]
    p = tmp_path / "rm" / "TestBehavior.xml"
    p.parent.mkdir()
    p.write_text(fx.build(**spec, offset=300))
    out = tmp_path / "rm.xml"
    merge_files(files["base"], [("A", files["a"]), ("RM", p)], out)
    pf = packfile.load(out)
    assert transitions_of(pf, "Idle") == [("dodge", 2)]   # A's addition kept, vanilla removed


def test_cli_merge_and_batch(files, tmp_path, capsys):
    out = tmp_path / "cli.xml"
    assert main(["merge", "--base", str(files["base"]), "--mod", str(files["a"]),
                 "--mod", str(files["b"]), "-o", str(out)]) == 0
    assert "0 conflicts" in capsys.readouterr().out
    # run: folder layout vanilla/ + one folder per mod, same relative path
    bo = tmp_path / "batch_out"
    assert main(["run", "--vanilla", str(files["base"].parent),
                 "--mods", str(files["a"].parent), str(files["b"].parent),
                 "-o", str(bo), "--xml"]) == 0
    assert (bo / "TestBehavior.xml").exists()
    assert main(["check", str(bo / "TestBehavior.xml")]) == 0
