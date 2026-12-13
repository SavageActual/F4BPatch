"""Built-in converter tests that need no game files: hand-made layouts, real format."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from f4bpatch import packfile                                          # noqa: E402
from f4bpatch.hkx import binary, container                             # noqa: E402
from f4bpatch.hkx.reflect import ClassDB, Layout, Member                # noqa: E402
from f4bpatch.packfile import HkObj, Ref, Struct, StructList, StrList, TokList  # noqa: E402


def db():
    nv = Layout("NamedVariant", 0x18, 8, [Member("name", 33, 0, 0), Member("className", 33, 0, 8),
                                          Member("variant", 20, 0, 0x10)])
    ev = Layout("Event", 0x10, 8, [Member("id", 7, 0, 0), Member("payload", 20, 25, 8)])
    root = Layout("hkRootLevelContainer", 0x10, 8, [Member("namedVariants", 22, 25, 0, struct="NamedVariant")])
    thing = Layout("Thing", 0x80, 16, [
        Member("memSizeAndRefCount", 8, 0, 8, flags=0x400),
        Member("name", 33, 0, 0x10), Member("speed", 11, 0, 0x18), Member("enable", 1, 0, 0x1c),
        Member("mode", 24, 3, 0x1d), Member("ids", 22, 7, 0x20), Member("child", 20, 25, 0x30),
        Member("names", 22, 33, 0x38), Member("event", 25, 0, 0x48, struct="Event"),
        Member("pos", 12, 0, 0x60), Member("children", 22, 20, 0x70)])
    return ClassDB({"hkRootLevelContainer": root, "Thing": thing},
                   {"NamedVariant": nv, "Event": ev}, enums={"MODE_LOOPING": 1})


def model():
    objs = {
        "#0001": HkObj("#0001", "hkRootLevelContainer", "0x2772c11e", Struct(namedVariants=StructList([
            Struct(name="Thing", className="Thing", variant=Ref("#0002"))]))),
        "#0002": HkObj("#0002", "Thing", "0x12345678", Struct(
            name=" Root\r\nThing", speed="0.25", enable="true", mode="1", ids=TokList(["1", "-2", "3"]),
            child=Ref("#0003"), names=StrList(["a", "", "bc"]),
            event=Struct(id="-1", payload=Ref(None)), pos="(1.0 2.0 3.0 1.0)",
            children=TokList([Ref("#0003")]))),
        "#0003": HkObj("#0003", "Thing", "0x12345678", Struct(
            name=Ref(None), speed="nan:0x7fc00001", enable="false", mode="MODE_LOOPING",
            ids=TokList(), child=Ref(None), names=StrList(), event=Struct(id="7", payload=Ref(None)),
            pos="(0.0 0.0 0.0 0.0)", children=TokList())),
    }
    pf = packfile.Packfile({"classversion": "11", "contentsversion": "hk_2014.1.0-r1",
                            "toplevelobject": "#0001"}, objs)
    return pf


def test_binary_write_read_write_is_stable(tmp_path):
    d = db()
    b1 = binary.write(model(), d)
    c = container.read(b1)
    assert c.version == "hk_2014.1.0-r1" and {n for _, n in c.data.virtual} == {"hkRootLevelContainer", "Thing"}
    pf = binary.read(b1, d)
    t = pf.objects["#0002"].params
    assert t["name"] == " Root\r\nThing" and t["speed"] == "0.25" and t["enable"] == "true"
    assert list(t["ids"]) == ["1", "-2", "3"] and list(t["names"]) == ["a", "", "bc"]
    assert pf.objects["#0003"].params["name"] == Ref(None)          # null string stays null
    assert pf.objects["#0003"].params["mode"] == "1"                 # enum name packed
    assert pf.objects["#0003"].params["speed"] == "nan:0x7fc00001"   # NaN payload exact
    assert binary.write(pf, d) == b1
    # and through XML
    x = tmp_path / "t.xml"
    packfile.save(pf, x)
    assert binary.write(packfile.load(x), d) == b1


def test_two_mods_adding_the_same_object_are_merged():
    from f4bpatch.merge import Merger, extract
    from f4bpatch.symbolic import SymGraph, SymObj
    base = SymGraph({}, "__data__", {"ROOT": SymObj("X", "0", Struct(child=Ref(None)))})

    def mod(items):
        g = SymGraph({}, "__data__", {
            "ROOT": SymObj("X", "0", Struct(child=Ref("ROOT/child"))),
            "ROOT/child": SymObj("Arr", "0", Struct(transitions=StructList(
                [Struct(eventId=e, toStateId=s) for e, s in items])))})
        return g
    m = Merger(base)
    m.apply(extract(base, mod([("1", "2")]), "A"), "A")
    m.apply(extract(base, mod([("3", "4")]), "B"), "B")
    tr = m.result().objects["ROOT/child"].params["transitions"]
    assert [(t["eventId"], t["toStateId"]) for t in tr] == [("1", "2"), ("3", "4")]
    assert m.conflicts == []
