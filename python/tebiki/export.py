"""Export a Houdini network to JSON for the teaching view.

Runs inside Houdini (needs ``hou``). The export reads the network as it is.
It never moves a node and never changes a flag.

Attribute summaries come from ``tebiki.core.cache``. With
``with_attributes=True`` the export refreshes that cache (which may cook);
otherwise it never cooks.
"""

import hou

from tebiki import core

EXPORT_VERSION = 1


def hda_info(network):
    """Return {"type", "version", "library"} of the HDA that owns ``network``, or None.

    The owner is ``network`` itself when it is an HDA instance, else the
    nearest HDA ancestor.
    """
    node = network
    while node is not None:
        definition = node.type().definition()
        if definition is not None:
            return {
                "type": node.type().name(),
                "version": definition.version() or "",
                "library": definition.libraryFilePath(),
            }
        node = node.parent()
    return None


def _flags(node):
    flags = {}
    for name, getter in (("display", "isDisplayFlagSet"), ("render", "isRenderFlagSet"),
                         ("bypass", "isBypassed"), ("template", "isTemplateFlagSet")):
        fn = getattr(node, getter, None)
        if fn is not None:
            try:
                flags[name] = bool(fn())
            except hou.Error:
                pass
    return flags


def _inputs(node):
    result = []
    for conn in node.inputConnections():
        src = conn.inputNode()
        if src is None:  # wire from a subnet indirect input
            item = conn.inputItem()
            result.append({"index": conn.inputIndex(), "from": None,
                           "indirect": item.name() if item is not None else None})
            continue
        result.append({"index": conn.inputIndex(), "from": src.name(),
                       "output": conn.outputIndex()})
    return result


def _code_parms(node, cache):
    """Names and languages of the code parms of ``node``'s type: string parms with a code
    editor (wrangle snippets, OpenCL kernels, Python). Derived code is left out."""
    key = node.type().name()
    if key not in cache:
        found = []
        for parm in node.parms():
            t = parm.parmTemplate()
            tags = t.tags() if t.type() == hou.parmTemplateType.String else {}
            if tags.get("editor") == "1" and tags.get("editorlang") and "generated" not in parm.name():
                found.append((parm.name(), tags["editorlang"].lower()))
        cache[key] = found
    return cache[key]


def _code(node, cache):
    """[{"parm", "lang", "text"}] for the non-empty code parms of ``node``. Never cooks."""
    result = []
    for name, lang in _code_parms(node, cache):
        parm = node.parm(name)
        if parm is None:
            continue
        try:
            text = parm.unexpandedString()  # the code as written: no backtick or $ expansion
        except hou.OperationFailed:  # an expression on the parm
            text = parm.evalAsString()
        if text.strip():
            result.append({"parm": name, "lang": lang, "text": text})
    return result


def export_network(network_path, with_attributes=False):
    """Return a JSON-ready dict of the network at ``network_path``."""
    network = hou.node(network_path)
    if network is None:
        raise ValueError("no node at %r" % network_path)

    box_of = {}
    boxes = []
    for box in network.networkBoxes():
        names = sorted(n.name() for n in box.nodes())
        for n in names:
            box_of[n] = box.name()
        pos, size = box.position(), box.size()
        boxes.append({
            "name": box.name(),
            "comment": box.comment(),
            "position": [pos[0], pos[1]],
            "size": [size[0], size[1]],
            "minimized": box.isMinimized(),
            "nodes": names,
        })

    states = {}
    if with_attributes:
        states = core.cache.refresh(network.path())["states"]

    nodes = []
    code_parms = {}  # node type name -> its code parms, found once per type
    for node in network.children():
        pos = node.position()
        entry = {
            "name": node.name(),
            "type": node.type().name(),
            "position": [pos[0], pos[1]],
            "inputs": _inputs(node),
            "flags": _flags(node),
            "box": box_of.get(node.name()),
        }
        code = _code(node, code_parms)
        if code:
            entry["code"] = code
        if with_attributes:
            entry["attributes"] = states.get(node.name())
        nodes.append(entry)

    return {
        "export": EXPORT_VERSION,
        "houdini": hou.applicationVersionString(),
        "network": network.path(),
        "category": network.childTypeCategory().name() if network.childTypeCategory() else None,
        "hda": hda_info(network),
        "boxes": boxes,
        "nodes": nodes,
    }
