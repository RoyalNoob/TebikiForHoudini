"""Attribute state per node, cached by version.

Shared with the Attribute Lifetime Viewer. For each SOP node in a network it
records counts, attribute names per class, groups, and what the node added or
removed compared with its inputs. For each Copernicus (COP) node it records
its outputs (type, resolution, channels), a one-line ``summary``, and the
``changes`` of type or resolution against its first input. COP states carry
``"kind": "cop"``. For each Solaris (LOP) node it records the prim count and
the prims added, removed and modified against its inputs
(``"kind": "lop"``). For each TOP node it records its work items, their
states, attributes, inputs and output files, and the attributes added or
removed against its input nodes (``"kind": "top"``). TOP nodes are only read:
Tebiki never cooks or generates work items. For each DOP node it records the
objects it creates and processes, and the data it attached to them
(``"kind": "dop"``), as last simulated: Tebiki never advances a simulation.

Cook cost rules (plan section 4.3):

* ``AttributeStateCache.refresh()`` is the only call that cooks. Call it once
  per state change, on the main thread (for example from a throttled event
  or a "refresh" button).
* ``snapshot()`` never cooks. HTTP handlers call only ``snapshot()``.
* The version of a network is read without cooking: node ids, names, input
  wires, ``cookCount()`` and ``needsToCook()``. When it matches the cached
  version, ``refresh()`` returns the cache.
"""

import contextlib
import threading

import hou

ATTRIB_CLASSES = ("point", "prim", "vertex", "detail")
GROUP_CLASSES = ("point", "prim", "edge")


def _attribs(geo):
    return {
        "point": {a.name() for a in geo.pointAttribs()},
        "prim": {a.name() for a in geo.primAttribs()},
        "vertex": {a.name() for a in geo.vertexAttribs()},
        "detail": {a.name() for a in geo.globalAttribs()},
    }


def _groups(geo):
    groups = {
        "point": {g.name() for g in geo.pointGroups()},
        "prim": {g.name() for g in geo.primGroups()},
        "edge": set(),
    }
    try:
        groups["edge"] = {g.name() for g in geo.edgeGroups()}
    except (AttributeError, hou.Error):
        pass
    return groups


VALUE_LIMIT = 2000000  # ponytail: elements per class read for value stats (~0.3 s); sample if lessons need more


def _num(x):
    """A float rounded to 4 significant digits, or an int. NaN and inf become None (JSON has neither)."""
    if x != x or abs(x) == float("inf"):
        return None
    return int(x) if float(x).is_integer() and abs(x) < 1e15 else float("%.4g" % x)


def _stats(array):
    """min, max and mean per component of an (n, size) numpy array."""
    lo, hi, mean = array.min(0), array.max(0), array.mean(0, dtype="float64")
    # Float noise turns a mean of 0 into -3.7e-11: call it 0 when tiny next to the range.
    mean = [0 if abs(m) < 1e-6 * max(abs(a), abs(b), 1e-30) else m for m, a, b in zip(mean, lo, hi)]
    return {"min": [_num(v) for v in lo], "max": [_num(v) for v in hi], "mean": [_num(v) for v in mean]}


def _values(geo):
    """Value stats per attribute: {class: {name: stats}}. Numeric attributes get min, max and
    mean per component; strings their count of unique values; detail attributes their value.
    Array and dictionary attributes are left out. Reads in bulk, never per element."""
    import numpy
    float32, int32 = hou.numericData.Float32, hou.numericData.Int32
    classes = (
        ("point", geo.pointAttribs(), "pointcount", geo.pointFloatAttribValuesAsString, geo.pointIntAttribValuesAsString),
        ("prim", geo.primAttribs(), "primitivecount", geo.primFloatAttribValuesAsString, geo.primIntAttribValuesAsString),
        ("vertex", geo.vertexAttribs(), "vertexcount", geo.vertexFloatAttribValuesAsString, geo.vertexIntAttribValuesAsString),
    )
    values = {}
    for cls, attribs, count_name, read_float, read_int in classes:
        count, out = geo.intrinsicValue(count_name), {}
        for a in attribs:
            kind = a.dataType()
            if a.isArrayType() or not count:
                continue
            if kind == hou.attribData.String:
                out[a.name()] = {"unique": len(a.strings())}
            elif kind not in (hou.attribData.Float, hou.attribData.Int):
                continue  # dictionaries
            elif count > VALUE_LIMIT:
                out[a.name()] = {"skipped": count}
            elif kind == hou.attribData.Float:
                data = numpy.frombuffer(read_float(a.name(), float_type=float32), dtype=numpy.float32)
                out[a.name()] = _stats(data.reshape(-1, a.size()))
            else:
                data = numpy.frombuffer(read_int(a.name(), int_type=int32), dtype=numpy.int32)
                out[a.name()] = _stats(data.reshape(-1, a.size()))
        values[cls] = out
    detail = {}
    for a in geo.globalAttribs():
        if a.isArrayType() or a.dataType() not in (hou.attribData.Float, hou.attribData.Int, hou.attribData.String):
            continue
        v = geo.attribValue(a.name())
        v = list(v) if isinstance(v, tuple) else [v]
        detail[a.name()] = {"value": [_num(x) if isinstance(x, (int, float)) else str(x)[:80] for x in v]}
    values["detail"] = detail
    return values


def _diff(mine, inputs):
    """Per class: names added by this node, and names in an input that it removed."""
    added, removed = {}, {}
    for cls in mine:
        upstream = set()
        for other in inputs:
            upstream |= other.get(cls, set())
        added[cls] = sorted(mine[cls] - upstream)
        removed[cls] = sorted(upstream - mine[cls]) if inputs else []
    return added, removed


def _bounds(geo):
    """{"center", "size"} of the bounding box, or {} for empty geometry."""
    if not geo.intrinsicValue("pointcount"):
        return {}
    box = geo.boundingBox()
    return {"center": [_num(round(v, 6)) for v in box.center()], "size": [_num(round(v, 6)) for v in box.sizevec()]}


def _raw_state(node):
    """Cook ``node`` and read its geometry. Return a dict of sets, or an error."""
    try:
        geo = node.geometry()
    except hou.Error as e:
        return {"error": str(e)}
    if geo is None:
        return {"error": "; ".join(node.errors()) or "no geometry"}
    return {
        "points": geo.intrinsicValue("pointcount"),
        "prims": geo.intrinsicValue("primitivecount"),
        "vertices": geo.intrinsicValue("vertexcount"),
        "attributes": _attribs(geo),
        "groups": _groups(geo),
        "values": _values(geo),
        "bounds": _bounds(geo),
    }


def _cop_output(node, index, data_type):
    """One COP output: its data type and, for an image layer, resolution and channels. Cooks."""
    out = {"name": node.outputNames()[index], "type": data_type}
    if data_type == "Geometry":
        geo = node.geometry(index)
        if geo is not None:
            out["points"] = geo.intrinsicValue("pointcount")
        return out
    if data_type == "VDB":
        return out
    layer = node.layer(index)
    if layer is None:  # not cooked (an error), or metadata only
        return out
    out["res"] = list(layer.bufferResolution())
    out["channels"] = layer.channelCount()
    out["constant"] = layer.isConstant()
    if not layer.isMetadataOnly():
        channels = range(layer.channelCount())  # the first call compiles a kernel (~1 s once per session)
        out["stats"] = {"min": [_num(layer.computeMin(c)) for c in channels],
                        "max": [_num(layer.computeMax(c)) for c in channels],
                        "mean": [_num(layer.computeAverage(c)) for c in channels]}
    return out


def _cop_raw_state(node):
    """Cook a Copernicus node and read each output. Return a dict, or an error."""
    try:
        outputs = [_cop_output(node, i, t) for i, t in enumerate(node.outputDataTypes())]
    except hou.Error as e:
        return {"error": str(e)}
    if node.errors():
        return {"error": "; ".join(node.errors())}
    return {"kind": "cop", "outputs": outputs}


def _describe(out):
    """'1024×1024 RGB', '200 pts Geometry', 'VDB'."""
    if "res" in out:
        return "%d×%d %s" % (out["res"][0], out["res"][1], out["type"])
    if "points" in out:
        return "%d pts %s" % (out["points"], out["type"])
    return out["type"]


def _cop_state(node, raw):
    """COP state for the view: outputs, a one-line summary, and what changed against
    the layer wired into the first input (type or resolution). The names of outputs
    differ per node type (noise, blur), so they are not diffed."""
    state = raw[node.name()]
    outputs = state["outputs"]
    first = outputs[0] if outputs else None
    summary = _describe(first) if first else "no outputs"
    if len(outputs) > 1:
        summary += " · %d outputs" % len(outputs)
    changes = []
    conn = next((c for c in node.inputConnections() if c.inputIndex() == 0 and c.inputNode()), None)
    src = conn and raw.get(conn.inputNode().name())
    if first and src and "outputs" in src and conn.outputIndex() < len(src["outputs"]):
        before = src["outputs"][conn.outputIndex()]
        if before["type"] != first["type"]:
            changes.append("%s → %s" % (before["type"], first["type"]))
        if before.get("res") and first.get("res") and before["res"] != first["res"]:
            changes.append("%d×%d → %d×%d" % tuple(before["res"] + first["res"]))
    return {"kind": "cop", "outputs": outputs, "summary": summary, "changes": changes}


MAX_PRIMS = 5000   # ponytail: stop reading a stage here; per-subtree reads if lessons need bigger stages
MAX_LISTED = 50    # prim paths kept per added/removed/modified list


def _lop_raw_state(node):
    """Cook a Solaris node and read its stage: {path: type} and the prims it says it changed."""
    try:
        stage = node.stage()
    except hou.Error as e:
        return {"error": str(e)}
    if stage is None or node.errors():
        return {"error": "; ".join(node.errors()) or "no stage"}
    prims, capped = {}, False
    for prim in stage.Traverse():
        path = str(prim.GetPath())
        if path == "/HoudiniLayerInfo":
            continue
        if len(prims) >= MAX_PRIMS:
            capped = True
            break
        prims[path] = prim.GetTypeName()
    return {"kind": "lop", "prims": prims, "capped": capped,
            "modified": sorted(str(p) for p in node.lastModifiedPrims())}


def _lop_state(node, raw):
    """LOP state for the view: prim count, and the prims added, removed and modified
    against its inputs."""
    state = raw[node.name()]
    prims = state["prims"]
    inputs = [raw[n.name()] for n in node.inputs()
              if n is not None and "prims" in raw.get(n.name(), {})]
    upstream, upstream_modified = set(), set()
    for s in inputs:
        upstream |= set(s["prims"])
        upstream_modified |= set(s["modified"])
    added = sorted(set(prims) - upstream)
    removed = sorted(upstream - set(prims)) if inputs else []
    # Modified: prims that were already there and that this node changed. A pass-through
    # node (a null, a merge) reports its inputs' last modified prims: those are not its own.
    # ponytail: an edit to a prim that the input also just edited is hidden too.
    modified = [p for p in state["modified"] if p in upstream and p in prims and p not in upstream_modified]
    summary = "%d%s prim%s" % (len(prims), "+" if state["capped"] else "", "" if len(prims) == 1 else "s")
    return {
        "kind": "lop",
        "summary": summary,
        "prims": len(prims),
        "delta": {"prims": len(prims) - len(upstream)} if inputs else None,
        "added": [{"path": p, "type": prims[p]} for p in added[:MAX_LISTED]],
        "removed": removed[:MAX_LISTED],
        "modified": [{"path": p, "type": prims[p]} for p in modified[:MAX_LISTED]],
    }


ITEM_STATES = {"CookedSuccess": "cooked", "CookedFail": "failed", "CookedCancel": "cancelled"}
MAX_ITEMS = 1000   # ponytail: work items read per TOP node for the attribute union; sample if lessons need more


def _top_raw_state(node):
    """Read a TOP node's work items as they are. Never cooks or generates.
    Return None for a TOP node that has no work items of its own (a scheduler)."""
    pdg_node = node.getPDGNode()
    if pdg_node is None or not hasattr(pdg_node, "workItems"):
        return None
    items = list(pdg_node.workItems)[:MAX_ITEMS]
    if node.errors():
        return {"error": "; ".join(node.errors())}
    counts, attribs, listed = {}, set(), []
    for w in items:
        state = str(w.state).rsplit(".", 1)[-1]
        state = ITEM_STATES.get(state, state.lower())
        counts[state] = counts.get(state, 0) + 1
        names = [a for a in w.attribNames() if not a.startswith("__")]  # __pdg_*: PDG's own
        attribs.update(names)
        if len(listed) < MAX_LISTED:
            fed_by = w.partitionItems if w.isPartition else w.dependencies
            entry = {"name": w.name, "state": state, "partition": w.isPartition,
                     "from": [d.name for d in fed_by][:10],
                     "attribs": {a: str(w.attribValue(a))[:80] for a in sorted(names)},
                     "outputs": [f.path for f in w.outputFiles][:10]}
            if w.isUnsuccessful:
                entry["log"] = w.logURI
            listed.append(entry)
    return {"kind": "top", "count": len(items), "states": counts, "attribs": attribs, "items": listed}


def _top_state(node, raw):
    """TOP state for the view: work items, their states, and the attributes added or
    removed against the items of the input nodes."""
    state = raw[node.name()]
    inputs = [raw[n.name()]["attribs"] for n in node.inputs()
              if n is not None and "attribs" in raw.get(n.name(), {})]
    (added, removed) = _diff({"item": state["attribs"]}, [{"item": a} for a in inputs])
    n = state["count"]
    summary = "%d item%s" % (n, "" if n == 1 else "s")
    if n:
        summary += " · " + ", ".join("%d %s" % (c, s) for s, c in sorted(state["states"].items()))
    return {
        "kind": "top",
        "summary": summary if n else "0 items (not cooked)",
        "count": n,
        "states": state["states"],
        "attribs": sorted(state["attribs"]),
        "added": added["item"],
        "removed": removed["item"],
        "items": state["items"],
    }


@contextlib.contextmanager
def _simulation_paused():
    """Turn simulation off while DOP data is read. With it on, listing the objects of a
    simulation first simulates up to the current frame; with it off, the read returns
    what is simulated already."""
    enabled = hou.simulationEnabled()
    if enabled:
        hou.setSimulationEnabled(False)
    try:
        yield
    finally:
        if enabled:
            hou.setSimulationEnabled(True)


def _dop_simulation(network):
    """The simulation that the DOP nodes in ``network`` belong to, or None. Never simulates."""
    node = next((n for n in network.children() if isinstance(n, hou.DopNode)), None)
    return node.simulation() if node is not None else None


MAX_OBJECTS = 50   # ponytail: objects whose data is read per simulation; sample if lessons need more


def _dop_geometry(obj):
    """{"points", "prims", "center", "size"} of a DOP object's Geometry data, or {}. Center and
    size are those of the bounding box; the object's transform moves the center."""
    geo = obj.geometry("Geometry") if obj.findSubData("Geometry") is not None else None
    if geo is None:
        return {}
    result = {"points": geo.intrinsicValue("pointcount"), "prims": geo.intrinsicValue("primitivecount")}
    if result["points"]:
        box = geo.boundingBox()
        result["center"] = [_num(round(v, 6)) for v in box.center() * obj.transform()]
        result["size"] = [_num(round(v, 6)) for v in box.sizevec()]
    return result


MAX_VOXELS = 5000000   # ponytail: per field; larger ones show only their resolution. Sample if lessons need more
MAIN_FIELDS = ("density", "temperature", "vel")   # listed first


def _dop_fields(obj):
    """{"fields": {name: {"res", "stats"}}, "center"} of a DOP object's fields (smoke, fire, fluid).
    Fields that are 0 everywhere are left out. The center is that of the smoke: the mean voxel
    position, weighted by density."""
    import numpy
    fields, center = {}, None
    for name, data in obj.subData().items():
        geo = obj.fieldGeometry(name) if data.dataType().endswith("Field") else None
        volumes = [p for p in geo.prims() if isinstance(p, hou.Volume)] if geo is not None else []
        if not volumes:
            continue
        res = volumes[0].resolution()
        if res[0] * res[1] * res[2] > MAX_VOXELS:
            fields[name] = {"res": list(res)}
            continue
        lo, hi, mean = zip(*[(v.volumeMin(), v.volumeMax(), v.volumeAverage()) for v in volumes])
        if not any(lo) and not any(hi):
            continue
        fields[name] = {"res": list(res), "stats": {"min": [_num(v) for v in lo], "max": [_num(v) for v in hi],
                                                    "mean": [_num(v) for v in mean]}}
        if name == "density":
            voxels = numpy.frombuffer(volumes[0].allVoxelsAsString(), numpy.float32).reshape(res[::-1])
            voxels = voxels.astype("float64").clip(0)
            total = voxels.sum()
            if total:
                index = [float((voxels.sum(tuple(a for a in range(3) if a != 2 - i)) * numpy.arange(res[i])).sum() / total)
                         for i in range(3)]
                # indexToPos takes whole numbers: go from the first voxel along each axis.
                origin = volumes[0].indexToPos((0, 0, 0))
                pos = origin
                for i in range(3):
                    step = volumes[0].indexToPos(tuple(int(i == j) for j in range(3))) - origin
                    pos = pos + step * index[i]
                center = [_num(round(v, 6)) for v in pos]
    order = sorted(fields, key=lambda n: (MAIN_FIELDS.index(n) if n in MAIN_FIELDS else len(MAIN_FIELDS), n))
    result = {"fields": {n: fields[n] for n in order}} if fields else {}
    if center:
        result["center"] = center
    return result


def dop_frame(dopnet, sim):
    """The scene frame ``sim``, the simulation of ``dopnet``, is at. Simulation time is not scene time: the DOP network has a
    start frame, an offset and a scale. Never simulates."""
    time = hou.hscriptExpression('dopsttot("%s", %r)' % (dopnet.path(), sim.time()))
    return round(hou.timeToFrame(time), 2)


def dop_solve_id(sim):
    """A number that grows each time a step of ``sim`` is solved; a cached step keeps its number.
    -1 without objects. Never simulates."""
    with _simulation_paused():
        return max((int(o.record("Basic").field("uniqueid").rsplit("-", 1)[-1], 16)
                    for o in sim.objects()), default=-1)


def _dop_data(objects, network):
    """{node name: {data path: {"data", "type", "objects"}}}: the data each node of ``network``
    attached to ``objects``. Each piece of data records its creator node, which can be
    inside an asset. Containers, and data under other data of the same node, are left out."""
    prefix = network.path().rstrip("/") + "/"
    found = {}

    def walk(data, path, parent, obj_name):
        for name, child in data.subData().items():
            if name.startswith("__"):  # temporary fields of a solver
                continue
            record = child.record("Basic")
            creator = (record.field("creator") if record is not None else None) or ""
            owner = creator[len(prefix):].split("/")[0] if creator.startswith(prefix) else None
            kind, child_path = child.dataType(), path + name
            container = kind.startswith("SIM_Container")
            if owner and owner != parent and not container:
                entry = found.setdefault(owner, {}).setdefault(
                    child_path, {"data": child_path, "type": kind, "objects": []})
                entry["objects"].append(obj_name)
            walk(child, child_path + "/", parent if container else owner or parent, obj_name)

    for obj in objects:
        walk(obj, "", None, obj.name())
    return found


def _dop_states(network):
    """{node name: state} of the DOP nodes in ``network``, as last simulated. Never simulates."""
    nodes = [n for n in network.children() if isinstance(n, hou.DopNode)]
    if not nodes:
        return {}
    states = {}
    with _simulation_paused():
        sim = _dop_simulation(network)
        objects = sim.objects()
        simulated = bool(objects)
        frame = dop_frame(nodes[0].dopNetNode(), sim) if simulated else None
        geometry = {o.objid(): dict(_dop_fields(o), **_dop_geometry(o)) for o in objects[:MAX_OBJECTS]}
        data = _dop_data(objects[:MAX_OBJECTS], network)
        for node in nodes:
            if node.errors():
                states[node.name()] = {"error": "; ".join(node.errors())}
                continue
            processed = node.processedObjects()
            n = len(processed)
            states[node.name()] = {
                "kind": "dop",
                "summary": "%d object%s" % (n, "" if n == 1 else "s") if simulated else "not simulated",
                "simulated": simulated,
                "frame": frame,
                "count": n,
                "created": [o.name() for o in node.createdObjects()][:MAX_LISTED],
                "objects": [dict(name=o.name(), **geometry.get(o.objid(), {})) for o in processed[:MAX_LISTED]],
                "data": sorted(data.get(node.name(), {}).values(), key=lambda d: d["data"])[:MAX_LISTED],
            }
    return states


def network_version(network):
    """A hashable key that changes when a cook result in ``network`` can change.

    Reading it never cooks.
    """
    key = [hou.frame()]
    sim = _dop_simulation(network)
    if sim is not None:  # reading these two does not simulate; reading the objects would
        key.append((sim.time(), sim.memoryUsage()))
    for node in network.children():
        inputs = tuple((c.inputIndex(), c.inputNode().sessionId() if c.inputNode() else -1,
                        c.outputIndex()) for c in node.inputConnections())
        key.append((node.sessionId(), node.name(), inputs,
                    node.cookCount(), node.needsToCook(),
                    bool(getattr(node, "isBypassed", lambda: False)()),
                    # TOP nodes: the count of work items per state changes on generate,
                    # cook and dirty, which cookCount does not follow.
                    tuple(node.workItemStates()) if isinstance(node, hou.TopNode) else None))
    return tuple(key)


def compute_states(network):
    """Return {node name: state}. Cooks every SOP, COP and LOP in ``network``; TOP and DOP
    nodes are only read."""
    raw = {}
    for node in network.children():
        if isinstance(node, hou.SopNode):
            raw[node.name()] = _raw_state(node)
        elif isinstance(node, hou.CopNode):
            raw[node.name()] = _cop_raw_state(node)
        elif isinstance(node, hou.LopNode):
            raw[node.name()] = _lop_raw_state(node)
        elif isinstance(node, hou.TopNode):
            state = _top_raw_state(node)
            if state is not None:
                raw[node.name()] = state

    states = _dop_states(network)
    for node in network.children():
        name = node.name()
        state = raw.get(name)
        if state is None:
            continue
        if "error" in state:
            states[name] = {"error": state["error"]}
            continue
        if state.get("kind") == "cop":
            states[name] = _cop_state(node, raw)
            continue
        if state.get("kind") == "lop":
            states[name] = _lop_state(node, raw)
            continue
        if state.get("kind") == "top":
            states[name] = _top_state(node, raw)
            continue
        input_states = [raw[n.name()] for n in node.inputs()
                        if n is not None and n.name() in raw and "error" not in raw[n.name()]]
        a_added, a_removed = _diff(state["attributes"], [s["attributes"] for s in input_states])
        g_added, g_removed = _diff(state["groups"], [s["groups"] for s in input_states])
        first = input_states[0] if input_states else None
        states[name] = {
            "points": state["points"],
            "prims": state["prims"],
            "vertices": state["vertices"],
            "delta": None if first is None else {
                "points": state["points"] - first["points"],
                "prims": state["prims"] - first["prims"],
            },
            "attributes": {cls: sorted(v) for cls, v in state["attributes"].items()},
            "groups": {cls: sorted(v) for cls, v in state["groups"].items()},
            "values": state["values"],
            "bounds": state["bounds"],
            "added": {"attributes": a_added, "groups": g_added},
            "removed": {"attributes": a_removed, "groups": g_removed},
        }
    return states


class AttributeStateCache(object):
    """Cache of ``compute_states`` per network path, keyed by ``network_version``."""

    def __init__(self):
        self._lock = threading.Lock()
        self._entries = {}  # path -> {"version", "serial", "states"}
        self._serial = 0
        self.compute_count = 0  # for tests: how many times a network was cooked

    def refresh(self, network_path):
        """Recompute when the network changed. Main thread only. May cook."""
        network = hou.node(network_path)
        if network is None:
            raise ValueError("no node at %r" % network_path)
        version = network_version(network)
        with self._lock:
            entry = self._entries.get(network_path)
            if entry is not None and entry["version"] == version:
                return entry
        states = compute_states(network)
        self.compute_count += 1
        # Cooking changes cookCount, so read the version again after it.
        version = network_version(network)
        with self._lock:
            self._serial += 1
            entry = {"version": version, "serial": self._serial, "states": states}
            self._entries[network_path] = entry
            return entry

    def snapshot(self, network_path):
        """Return {"serial", "states"} from the cache, or None. Never cooks."""
        with self._lock:
            entry = self._entries.get(network_path)
            if entry is None:
                return None
            return {"serial": entry["serial"], "states": entry["states"]}

    def is_stale(self, network_path):
        """True when the cache is missing or older than the network. Never cooks."""
        network = hou.node(network_path)
        with self._lock:
            entry = self._entries.get(network_path)
        return entry is None or network is None or entry["version"] != network_version(network)

    def clear(self):
        with self._lock:
            self._entries.clear()


# One cache per Houdini session, shared by the view and the Attribute Lifetime Viewer.
cache = AttributeStateCache()
