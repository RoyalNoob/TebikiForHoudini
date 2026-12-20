"""Load a lesson's scene, and check a lesson against it. Needs ``hou`` (hython is enough).

    hython -m tebiki.lesson check --scene <lesson.json>
"""

import hou

from tebiki import experiment, export, lesson as lesson_mod


def load_source(path, les):
    """Open or build the lesson's scene, as Start Lesson does (without asking). Return the network.

    A "hip" source replaces the scene. An "otl" source installs the asset and
    creates the asset node at source.node (default: the lesson's network path),
    if missing. "unlock" unlocks that asset node.
    """
    src = les.get("source") or {}
    expand = hou.text.expandString
    asset = None
    if "hip" in src:
        hou.hipFile.load(lesson_mod.source_path(path, src["hip"], expand), suppress_save_prompt=True)
    elif "otl" in src:
        hou.hda.installFile(lesson_mod.source_path(path, src["otl"], expand))
        asset_path = src.get("node", les["network"])
        asset = hou.node(asset_path)
        if asset is None:
            parent_path, name = asset_path.rsplit("/", 1)
            parent = hou.node(parent_path or "/")
            if parent is None:
                raise RuntimeError("Tebiki: %s does not exist" % (parent_path or "/"))
            asset = parent.createNode(src["type"], name)
    network = hou.node(les["network"])
    if network is None:
        raise RuntimeError("Tebiki: the lesson's network %s is not in the scene" % les["network"])
    if src.get("unlock"):
        (asset or network).allowEditingOfContents()
    return network


def check_scene(path, les):
    """Load the lesson's scene and compare the lesson with it. Return (errors, warnings).

    Errors break the lesson for the learner: missing nodes, experiment parms that
    are missing or cannot be restored. Warnings: HDA pin, cook errors, experiment
    start values that differ from the scene, groups that no longer match their box.
    """
    errors, warnings = [], []
    try:
        network = load_source(path, les)
    except hou.LoadWarning as e:  # the scene loaded; it only has warnings
        warnings.append("scene loaded with warnings: %s" % str(e).strip().splitlines()[0])
        network = hou.node(les["network"])
    except (hou.Error, RuntimeError, OSError) as e:
        return ["cannot load the scene: %s" % e], []
    if network is None:
        return ["the lesson's network %s is not in the scene" % les["network"]], warnings

    ex = export.export_network(network.path())
    for w in lesson_mod.check_pin(les, ex):
        (errors if "missing" in w else warnings).append(w)

    for child in network.children():
        kind = child.type().name()
        if kind.startswith("rop_") or kind.endswith("_rop") or \
                not isinstance(child, (hou.SopNode, hou.CopNode, hou.LopNode)):
            continue  # never cook an output driver: it could write files
        try:
            child.cook()
        except hou.OperationFailed:
            pass  # reported through errors() below
        if child.errors():
            warnings.append("node %r has cook errors: %s" % (child.name(), child.errors()[0]))

    for i, s in enumerate(les.get("steps", [])):
        exp = s.get("experiment")
        node = exp and network.node(exp["node"])
        if not node:
            continue  # a missing node is reported by check_pin
        parm = node.parm(exp["parm"])
        where = "steps[%d] experiment %s/%s" % (i, exp["node"], exp["parm"])
        if parm is None:
            errors.append("%s: parm not found" % where)
        elif parm.keyframes() or experiment._has_expression(parm):
            errors.append("%s: the parm has an expression or keyframes; the experiment cannot restore it" % where)
        elif not experiment._same(experiment._value(parm), exp["from"]):
            warnings.append("%s: 'from' is %r, the scene has %r (the experiment sets 'from' first)"
                            % (where, exp["from"], experiment._value(parm)))

    by_name = {n["name"]: n for n in ex["nodes"]}
    for i, s in enumerate(les.get("steps", [])):
        node = s.get("lines") and by_name.get(s["nodes"][0])
        if not node:
            continue  # no lines, or a missing node (reported by check_pin)
        code = node.get("code")
        if not code:
            warnings.append("steps[%d] lines: node %r has no code" % (i, node["name"]))
            continue
        count = len(code[0]["text"].splitlines())
        if s["lines"][1] > count:
            warnings.append("steps[%d] lines %d-%d: %s/%s has only %d lines"
                            % (i, s["lines"][0], s["lines"][1], node["name"], code[0]["parm"], count))

    boxes = {b["name"]: set(b["nodes"]) for b in ex["boxes"]}
    for g in les.get("groups", []):
        if g["source"] != "networkbox" or not g["nodes"]:
            continue
        nodes = set(g["nodes"])
        name, box = max(boxes.items(), key=lambda b: len(b[1] & nodes), default=(None, set()))
        if not box & nodes:
            warnings.append("group %r: source is networkbox, but no box holds its nodes" % g["id"])
            continue
        outside, extra = sorted(nodes - box), sorted(box - nodes)
        if outside:
            warnings.append("group %r: not in box %s: %s" % (g["id"], name, ", ".join(outside)))
        if extra:
            warnings.append("group %r: box %s also has: %s" % (g["id"], name, ", ".join(extra)))
    return errors, warnings
