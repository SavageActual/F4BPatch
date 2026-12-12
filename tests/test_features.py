import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from f4bpatch import ba2, mo2, packfile, symbolic       # noqa: E402
from f4bpatch.cli import main                           # noqa: E402
from f4bpatch.driver import merge_files, resolve_vanilla  # noqa: E402
from f4bpatch.options import Options                    # noqa: E402
from f4bpatch.packfile import HkObj, Ref, Struct        # noqa: E402
import fixtures as fx                                   # noqa: E402
from test_merge import by_name, tables, transitions_of, state_id  # noqa: E402


def write(tmp_path, name, spec=None, text=None):
    p = tmp_path / name / "TestBehavior.xml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text if text is not None else fx.build(**spec))
    return p


@pytest.fixture
def base(tmp_path):
    return write(tmp_path, "base", fx.BASE)


@pytest.fixture
def mod_a(tmp_path):
    return write(tmp_path, "a", fx.MOD_A)


def edit(src, dest, fn):
    pf = packfile.load(src)
    fn(pf)
    dest.parent.mkdir(parents=True, exist_ok=True)
    packfile.save(pf, dest)
    return dest


def states(pf):
    return [pf.objects[r.target].params["name"] for r in by_name(pf, "RootSM").params["states"]]


# ---------------------------------------------------------------- limits that were fixed

def test_moved_node_still_receives_other_mods_edits(tmp_path, base):
    """Mod M wraps WalkClip in a new modifier generator (the clip moves parent).
    Mod X edits WalkClip in its vanilla position. Both edits must land on one clip."""
    def wrap(pf):
        walk_state, clip = by_name(pf, "Walk"), by_name(pf, "WalkClip")
        cid = walk_state.params["generator"].target
        pf.objects["#9000"] = HkObj("#9000", "hkbModifierGenerator", "0x0", Struct(
            variableBindingSet=Ref(None), name="WalkWrapper", modifier=Ref(None),
            generator=Ref(cid)))
        walk_state.params["generator"] = Ref("#9000")
        clip.params["mode"] = "MODE_SINGLE_PLAY"
    m = edit(base, tmp_path / "m" / "TestBehavior.xml", wrap)

    def faster(pf):
        by_name(pf, "WalkClip").params["playbackSpeed"] = "2.000000"
    x = edit(base, tmp_path / "x" / "TestBehavior.xml", faster)

    out = tmp_path / "moved.xml"
    rep = merge_files(base, [("M", m), ("X", x)], out)
    pf = packfile.load(out)
    clips = [o for o in pf.objects.values() if o.params.get("name") == "WalkClip"]
    assert len(clips) == 1
    assert clips[0].params["mode"] == "MODE_SINGLE_PLAY"      # M's edit
    assert clips[0].params["playbackSpeed"] == "2.000000"     # X's edit
    wrapper = by_name(pf, "WalkWrapper")
    assert by_name(pf, "Walk").params["generator"] == Ref(wrapper.id)
    assert any("moved node" in c for c in rep["changes"])

    # without move detection X's edit is lost on the orphaned vanilla copy
    out2 = tmp_path / "nomove.xml"
    merge_files(base, [("M", m), ("X", x)], out2, Options(detect_moves=False,
                                                          output_format="xml"))
    assert by_name(packfile.load(out2), "WalkClip").params["playbackSpeed"] != "2.000000"


def test_reorder_is_applied_and_keeps_other_additions(tmp_path, base, mod_a):
    def swap(pf):
        sm = by_name(pf, "RootSM")
        sm.params["states"].reverse()
    r = edit(base, tmp_path / "r" / "TestBehavior.xml", swap)
    out = tmp_path / "re.xml"
    merge_files(base, [("A", mod_a), ("R", r)], out)
    assert states(packfile.load(out)) == ["Walk", "Idle", "Dodge"]
    out2 = tmp_path / "re2.xml"
    merge_files(base, [("A", mod_a), ("R", r)], out2,
                Options(honour_reorder=False, output_format="xml"))
    assert states(packfile.load(out2)) == ["Idle", "Walk", "Dodge"]


def test_prune_removed_event_only_when_unused(tmp_path, base, mod_a):
    spec = dict(fx.BASE, events=["walkStart"],
                states=[fx.BASE["states"][0], dict(name="Walk", id=1, clip="WalkClip")])
    p = write(tmp_path, "p", spec)
    opts = Options(prune_removed=True, output_format="xml")

    out = tmp_path / "pr.xml"
    rep = merge_files(base, [("P", p)], out, opts)
    assert tables(packfile.load(out))[0] == ["walkStart"]
    assert any("removed unused event 'walkStop'" in c for c in rep["changes"])

    # Mod A's Dodge state still uses walkStop, so it must survive
    out2 = tmp_path / "pr2.xml"
    rep = merge_files(base, [("A", mod_a), ("P", p)], out2, opts)
    pf = packfile.load(out2)
    assert "walkStop" in tables(pf)[0]
    assert transitions_of(pf, "Dodge") == [("walkStop", 0)]
    # default: deleted events are kept
    out3 = tmp_path / "pr3.xml"
    merge_files(base, [("P", p)], out3)
    assert tables(packfile.load(out3))[0] == ["walkStart", "walkStop"]


# ---------------------------------------------------------------- conflict options

@pytest.fixture
def conflicting(tmp_path, base, mod_a):
    b = write(tmp_path, "b2", dict(fx.MOD_B, clip_speed={"IdleClip": "0.800000"}))
    return base, mod_a, b


def speed(out):
    return by_name(packfile.load(out), "IdleClip").params["playbackSpeed"]


def test_policy_earlier(tmp_path, conflicting):
    base, a, b = conflicting
    out = tmp_path / "e.xml"
    rep = merge_files(base, [("A", a), ("B", b)], out,
                      Options(conflict_policy="earlier", output_format="xml"))
    assert speed(out) == "1.250000" and rep["conflicts"][0]["winner"] == "A"


def test_policy_strict_writes_nothing(tmp_path, conflicting):
    base, a, b = conflicting
    out = tmp_path / "s.xml"
    rep = merge_files(base, [("A", a), ("B", b)], out,
                      Options(conflict_policy="strict", output_format="xml"))
    assert "error" in rep and not out.exists()


def test_manual_resolution(tmp_path, conflicting):
    base, a, b = conflicting
    probe = merge_files(base, [("A", a), ("B", b)], tmp_path / "p.xml", dry_run=True)
    c = probe["conflicts"][0]
    key = f"{c['graph']}::{c['where']}"
    out = tmp_path / "r.xml"
    for policy in ("later", "strict"):     # a resolved conflict also satisfies strict
        rep = merge_files(base, [("A", a), ("B", b)], out,
                          Options(conflict_policy=policy, resolutions={key: "A"},
                                  output_format="xml"))
        assert speed(out) == "1.250000"
        assert rep["conflicts"][0]["resolved"] and "error" not in rep


def test_index_field_detection():
    symbolic.configure([], [])
    k = symbolic._field_kind
    assert k({}, "alarmEventId") == "events"
    assert k({}, "someNewEventIndex") == "events"
    assert k({}, "blendVariableIndex") == "vars"
    assert k({"bindingType": "0"}, "variableIndex") is None
    assert k({}, "bitIndex") is None and k({}, "playbackSpeed") is None
    symbolic.configure(["myTrigger"], ["myVar"])
    assert k({}, "myTrigger") == "events" and k({}, "myVar") == "vars"
    symbolic.configure([], [])


# ---------------------------------------------------------------- sources

def test_ba2_vanilla_read_directly(tmp_path):
    data = tmp_path / "Data"
    data.mkdir()
    ba2.write_archive(data / "Fallout4 - Animations.ba2", {
        r"Meshes\Actors\Test\Behaviors\TestBehavior.hkx": b"BASE",
        r"Meshes\Actors\Test\Animations\Walk.hkx": b"CLIP",
    })
    ba2.write_archive(data / "DLCRobot - Main.ba2", {
        r"Meshes\Actors\Test\Behaviors\TestBehavior.hkx": b"DLC",
        r"Meshes\Actors\Robot\Behaviors\RobotBehavior.hkx": b"ROBOT",
    }, compress=False)
    van = resolve_vanilla(data, Options(cache_dir=str(tmp_path / "cache")), log=lambda *_: 0)
    assert (van / "Actors/Test/Behaviors/TestBehavior.hkx").read_bytes() == b"DLC"
    assert (van / "Actors/Robot/Behaviors/RobotBehavior.hkx").read_bytes() == b"ROBOT"
    assert not (van / "Actors/Test/Animations").exists()       # clips are skipped
    # second call is served from the cache
    assert resolve_vanilla(data, Options(cache_dir=str(tmp_path / "cache")),
                           log=lambda *_: 0) == van


def test_mo2_profile_order_and_run(tmp_path):
    inst = tmp_path / "MO2"
    rel = Path("Meshes/Actors/Test/Behaviors/TestBehavior.xml")
    for mod, spec in (("Dodge Mod", fx.MOD_A), ("Roll Mod", fx.MOD_B), ("Off Mod", fx.MOD_A)):
        p = inst / "mods" / mod / rel
        p.parent.mkdir(parents=True)
        p.write_text(fx.build(**spec))
    (inst / "mods" / "Textures Only").mkdir(parents=True)
    prof = inst / "profiles" / "Default"
    prof.mkdir(parents=True)
    (prof / "modlist.txt").write_text("# comment\n+Roll Mod\n-Off Mod\n+Textures Only\n"
                                      "+Dodge Mod\n+Unofficial Patch_separator\n")
    loaded = mo2.load_profile(inst, "Default")
    assert [n for n, _, _ in loaded] == ["Dodge Mod", "Roll Mod"]     # low -> high
    assert mo2.list_profiles(inst) == ["Default"]

    van = tmp_path / "vanilla" / rel
    van.parent.mkdir(parents=True)
    van.write_text(fx.build(**fx.BASE))
    out = inst / "mods" / "Behaviour Merge" / "Meshes"
    assert main(["run", "--vanilla", str(tmp_path / "vanilla"), "--mo2", str(inst),
                 "--profile", "Default", "-o", str(out), "--xml"]) == 0
    pf = packfile.load(out / "actors/test/behaviors/TestBehavior.xml")
    assert state_id(pf, "Roll") == 3 and "dodge" in tables(pf)[0]
    assert (out / "f4bpatch_report.txt").exists()
