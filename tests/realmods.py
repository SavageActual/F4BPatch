"""Build realistic test mods from a real vanilla graph (needs the game exe; not shipped data).

make_mod(pf, label, event, var=None, state_id=None, speed=None) edits a Packfile the way a
behaviour mod would: a new event (and optionally a variable), a new state with its own clip
in the root state machine, a transition into it from the first state, and optionally a
binding of the new clip's playbackSpeed to the new variable.
"""
import copy

from f4bpatch.packfile import HkObj, Ref, Struct, StructList, StrList, TokList


def _first(pf, cls):
    return next(o for o in pf.objects.values() if o.cls == cls)


def _new_id(pf):
    n = max(int(k[1:]) for k in pf.objects) + 1
    return "#%04d" % n


def make_mod(pf, label, event, var=None, state_id=None, speed=None):
    pf = copy.deepcopy(pf)
    sd = _first(pf, "hkbBehaviorGraphStringData").params
    gd = _first(pf, "hkbBehaviorGraphData").params
    vs = pf.objects[gd["variableInitialValues"].target].params
    sd["eventNames"].append(event)
    gd["eventInfos"].append(Struct(flags="0"))
    ev_index = len(sd["eventNames"]) - 1
    var_index = None
    if var:
        sd["variableNames"].append(var)
        gd["variableInfos"].append(Struct(role=Struct(role="0", flags="0"), type="4"))
        vs["wordVariableValues"].append(Struct(value="1065353216"))   # 1.0f
        if len(gd["variableBounds"]):
            pass                                  # bounds only cover leading variables
        var_index = len(sd["variableNames"]) - 1

    graph = _first(pf, "hkbBehaviorGraph").params
    sm = pf.objects[graph["rootGenerator"].target]
    if sm.cls != "hkbStateMachine":
        raise ValueError("root generator is not a state machine")
    states = [pf.objects[r.target] for r in sm.params["states"]]
    ids = [int(s.params["stateId"]) for s in states]
    sid = state_id if state_id is not None else max(ids) + 1

    template_clip = _first(pf, "hkbClipGenerator")
    clip_id, bind_id, state_obj_id, trans_id = (None,) * 4
    clip_id = _new_id(pf)
    clip = HkObj(clip_id, "hkbClipGenerator", template_clip.sig, copy.deepcopy(template_clip.params))
    clip.params["name"] = f"{label}Clip"
    clip.params["animationName"] = f"Actors\\Character\\Animations\\{label}.hkx"
    clip.params["triggers"] = Ref(None)
    clip.params["variableBindingSet"] = Ref(None)
    if speed:
        clip.params["playbackSpeed"] = speed
    pf.objects[clip_id] = clip
    if var_index is not None:
        bind_id = _new_id(pf)
        tmpl = next((o for o in pf.objects.values() if o.cls == "hkbVariableBindingSet"), None)
        b = Struct(memberPath="playbackSpeed", memberClass=Ref(None), offsetInObjectPlusOne="0",
                   offsetInArrayPlusOne="0", rootVariableIndex="0", variableIndex=str(var_index),
                   bitIndex="-1", bindingType="0", memberType="0", variableType="0", flags="0")
        if tmpl:
            proto = tmpl.params["bindings"][0]
            b = Struct((k, b.get(k, copy.deepcopy(v))) for k, v in proto.items())
        pf.objects[bind_id] = HkObj(bind_id, "hkbVariableBindingSet",
                                    tmpl.sig if tmpl else "0x0",
                                    Struct(bindings=StructList([b]), indexOfBindingToEnable="-1"))
        clip.params["variableBindingSet"] = Ref(bind_id)
    tmpl_state = states[0]
    state_obj_id = _new_id(pf)
    st = HkObj(state_obj_id, "hkbStateMachineStateInfo", tmpl_state.sig,
               copy.deepcopy(tmpl_state.params))
    st.params.update(name=f"{label}State", stateId=str(sid), generator=Ref(clip_id),
                     transitions=Ref(None), enterNotifyEvents=Ref(None),
                     exitNotifyEvents=Ref(None), variableBindingSet=Ref(None))
    st.params["listeners"] = TokList()
    pf.objects[state_obj_id] = st
    sm.params["states"].append(Ref(state_obj_id))

    # transition from the first state on the new event
    first = states[0]
    tr = first.params.get("transitions")
    if not isinstance(tr, Ref) or tr.target is None:
        trans_id = _new_id(pf)
        tmpl = _first(pf, "hkbStateMachineTransitionInfoArray")
        pf.objects[trans_id] = HkObj(trans_id, tmpl.cls, tmpl.sig,
                                     Struct(transitions=StructList(), hasEventlessTransitions="false",
                                            hasTimeBoundedTransitions="false"))
        first.params["transitions"] = Ref(trans_id)
        tr = Ref(trans_id)
    arr = pf.objects[tr.target].params["transitions"]
    proto = next(o for o in pf.objects.values()
                 if o.cls == "hkbStateMachineTransitionInfoArray" and o.params["transitions"]
                 ).params["transitions"][0]
    t = copy.deepcopy(proto)
    t.update(eventId=str(ev_index), toStateId=str(sid), fromNestedStateId="0",
             toNestedStateId="0", condition=Ref(None))
    arr.append(t)
    return pf, sid
