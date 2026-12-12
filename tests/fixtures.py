"""Synthetic Fallout 4-style behaviour graphs (hk_2014.1.0-r1 packfile XML).

Each variant numbers its objects differently, as a real repack would.
"""


def _obj(oid, cls, body):
    return f'<hkobject name="#{oid:04d}" class="{cls}" signature="0x0">\n{body}\n</hkobject>'


def _p(name, val):
    return f'<hkparam name="{name}">{val}</hkparam>'


def _strs(name, items):
    inner = "".join(f"<hkcstring>{s}</hkcstring>" for s in items)
    return f'<hkparam name="{name}" numelements="{len(items)}">{inner}</hkparam>'


def _structs(name, items):
    inner = "".join("<hkobject>" + "".join(_p(k, v) for k, v in it.items()) + "</hkobject>"
                    for it in items)
    return f'<hkparam name="{name}" numelements="{len(items)}">{inner}</hkparam>'


def _refs(name, ids):
    return f'<hkparam name="{name}" numelements="{len(ids)}">{" ".join(ids)}</hkparam>'


def build(events, variables, states, clip_speed, offset=0, extra_bindings=None,
          wildcard=None):
    """states: list of dicts(name, id, clip, transitions=[(event, to_state_id)])."""
    n = [100 + offset]

    def nid():
        n[0] += 7
        return f"#{n[0]:04d}"

    objs = []
    root, graph, data, sdata, vals, sm = (nid() for _ in range(6))
    state_ids = []
    for st in states:
        sid, gid, tid = nid(), nid(), nid()
        state_ids.append(sid)
        bind = "null"
        b = (extra_bindings or {}).get(st["clip"])
        if b:
            bind = nid()
            objs.append(_obj(int(bind[1:]), "hkbVariableBindingSet",
                             _structs("bindings", [{"memberPath": b[0],
                                                    "variableIndex": str(variables.index(b[1])),
                                                    "bitIndex": "-1",
                                                    "bindingType": "BINDING_TYPE_VARIABLE"}])
                             + _p("indexOfBindingToEnable", "-1")))
        objs.append(_obj(int(gid[1:]), "hkbClipGenerator",
                         _p("variableBindingSet", bind) + _p("name", st["clip"]) +
                         _p("animationName", f"Actors\\Test\\{st['clip']}.hkx") +
                         _p("playbackSpeed", clip_speed.get(st["clip"], "1.000000")) +
                         _p("mode", "MODE_LOOPING")))
        trans = [{"triggerInterval": "", "eventId": str(events.index(e)),
                  "toStateId": str(to), "fromNestedStateId": "0", "toNestedStateId": "0",
                  "priority": "0", "flags": "0"} for e, to in st.get("transitions", [])]
        objs.append(_obj(int(tid[1:]), "hkbStateMachineTransitionInfoArray",
                         _structs("transitions", trans)))
        enter = st.get("enter")
        objs.append(_obj(int(sid[1:]), "hkbStateMachineStateInfo",
                         _p("variableBindingSet", "null") +
                         _p("enterNotifyEvents", "null") + _p("transitions", tid) +
                         _p("generator", gid) + _p("name", st["name"]) +
                         _p("stateId", str(st["id"])) + _p("probability", "1.000000") +
                         _p("enable", "true")))
    wild = "null"
    if wildcard:
        wild = nid()
        objs.append(_obj(int(wild[1:]), "hkbStateMachineTransitionInfoArray",
                         _structs("transitions", [{"triggerInterval": "",
                                                   "eventId": str(events.index(e)),
                                                   "toStateId": str(to),
                                                   "fromNestedStateId": "0",
                                                   "toNestedStateId": "0", "priority": "0",
                                                   "flags": "0"} for e, to in wildcard])))
    objs.append(_obj(int(sm[1:]), "hkbStateMachine",
                     _p("variableBindingSet", "null") + _p("name", "RootSM") +
                     _p("eventToSendWhenStateOrTransitionChanges",
                        "<hkobject>" + _p("id", "-1") + _p("payload", "null") + "</hkobject>") +
                     _p("startStateId", str(states[0]["id"])) +
                     _p("returnToPreviousStateEventId", "-1") +
                     _p("syncVariableIndex", "-1") +
                     _refs("states", state_ids) + _p("wildcardTransitions", wild)))
    objs.append(_obj(int(sdata[1:]), "hkbBehaviorGraphStringData",
                     _strs("eventNames", events) + _strs("attributeNames", []) +
                     _strs("variableNames", variables) + _strs("characterPropertyNames", [])))
    objs.append(_obj(int(vals[1:]), "hkbVariableValueSet",
                     _structs("wordVariableValues", [{"value": "0"} for _ in variables]) +
                     '<hkparam name="quadVariableValues" numelements="0"></hkparam>' +
                     '<hkparam name="variantVariableValues" numelements="0"></hkparam>'))
    objs.append(_obj(int(data[1:]), "hkbBehaviorGraphData",
                     '<hkparam name="attributeDefaults" numelements="0"></hkparam>' +
                     _structs("variableInfos",
                              [{"type": "VARIABLE_TYPE_REAL"} for _ in variables]) +
                     '<hkparam name="characterPropertyInfos" numelements="0"></hkparam>' +
                     _structs("eventInfos", [{"flags": "0"} for _ in events]) +
                     '<hkparam name="variableBounds" numelements="0"></hkparam>' +
                     _p("variableInitialValues", vals) + _p("stringData", sdata)))
    objs.append(_obj(int(graph[1:]), "hkbBehaviorGraph",
                     _p("variableBindingSet", "null") + _p("name", "TestBehavior.hkb") +
                     _p("variableMode", "VARIABLE_MODE_DISCARD_WHEN_INACTIVE") +
                     _p("rootGenerator", sm) + _p("data", data)))
    objs.append(_obj(int(root[1:]), "hkRootLevelContainer",
                     '<hkparam name="namedVariants" numelements="1"><hkobject>' +
                     _p("name", "hkbBehaviorGraph") + _p("className", "hkbBehaviorGraph") +
                     _p("variant", graph) + "</hkobject></hkparam>"))
    return ('<?xml version="1.0" encoding="ascii"?>\n'
            f'<hkpackfile classversion="11" contentsversion="hk_2014.1.0-r1" '
            f'toplevelobject="{root}"><hksection name="__data__">\n'
            + "\n".join(objs) + "\n</hksection></hkpackfile>\n")


BASE = dict(
    events=["walkStart", "walkStop"], variables=["Speed"],
    states=[dict(name="Idle", id=0, clip="IdleClip", transitions=[("walkStart", 1)]),
            dict(name="Walk", id=1, clip="WalkClip", transitions=[("walkStop", 0)])],
    clip_speed={})

# Mod A: new 'dodge' event + Dodge state (id 2), Idle->Dodge transition, faster idle clip
MOD_A = dict(
    events=["walkStart", "walkStop", "dodge"], variables=["Speed"],
    states=[dict(name="Idle", id=0, clip="IdleClip",
                 transitions=[("walkStart", 1), ("dodge", 2)]),
            dict(name="Walk", id=1, clip="WalkClip", transitions=[("walkStop", 0)]),
            dict(name="Dodge", id=2, clip="DodgeClip", transitions=[("walkStop", 0)])],
    clip_speed={"IdleClip": "1.250000"}, offset=500)

# Mod B: new 'roll' event + RollSpeed variable + Roll state that ALSO uses id 2,
#        a binding to the new variable, and a wildcard transition into Roll
MOD_B = dict(
    events=["walkStart", "walkStop", "roll"], variables=["Speed", "RollSpeed"],
    states=[dict(name="Idle", id=0, clip="IdleClip",
                 transitions=[("walkStart", 1), ("roll", 2)]),
            dict(name="Walk", id=1, clip="WalkClip", transitions=[("walkStop", 0)]),
            dict(name="Roll", id=2, clip="RollClip", transitions=[("walkStop", 0)])],
    clip_speed={}, offset=900,
    extra_bindings={"RollClip": ("playbackSpeed", "RollSpeed")},
    wildcard=[("roll", 2)])
