"""Layout B: mark the lesson on Houdini's own network editor.

Draws outlines over the real nodes with overlay shapes; it never changes the
scene (no colors, comments or minimized boxes).

The editor clears its overlay on UI events, so the shapes are set again on
every event: a wrapper around ``nodegraphhooks.createEventHandler`` adds a
pending action that never completes and re-applies the shapes each time
(the approach of attribute-helper's overlay.py).

GUI only: ``nodegraphbase`` and ``nodegraphhooks`` exist only with a window.
Another tool that also sets overlay shapes (attribute-helper) replaces ours
for the same event, and the other way round: only one overlay shows at a time.
"""

import hou

_MARKER = "_tebiki_overlay"
_state = {"network": None, "marks": [], "hidden": False}   # marks: [(node name, (r, g, b), alpha, fill, pad)]


def active():
    return _state["network"] is not None


def set_hidden(hidden):
    """Hide the marks while the lesson pane is not visible, without forgetting them."""
    if _state["hidden"] != hidden:
        _state["hidden"] = hidden
        push()

ACCENT = (0.43, 0.63, 1.0)   # --accent of the dark theme
AMBER = (1.0, 0.78, 0.24)    # the step outline on a group whose color is close to ACCENT
HALO = (0.05, 0.05, 0.05)    # dark lines on both sides of the step outline
PAD = 0.12                   # network units between nested outlines


def _step_color(group_rgb):
    """ACCENT or AMBER, whichever is further from the group's fill."""
    def dist(a, b):
        return sum((x - y) ** 2 for x, y in zip(a, b))
    if group_rgb is None:
        return ACCENT
    return ACCENT if dist(ACCENT, group_rgb) >= dist(AMBER, group_rgb) else AMBER


def _color(hex_or_rgb):
    if isinstance(hex_or_rgb, str):
        h = hex_or_rgb.lstrip("#")
        if len(h) == 6:
            return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
        return ACCENT
    return tuple(hex_or_rgb)


# Node classes drawn as variable-size rectangles rather than Shape Palette outlines.
# NetworkShapeNodeShape scales a fixed-aspect node shape instead of filling rect,
# so these need NetworkShapeBox (matching Houdini's nodegraph.py).
_BOX_NODES = tuple(c for c in (
    getattr(hou, name, None)
    for name in ("CopNode", "Cop2Node", "VopNode", "ShopNode", "UniNode")
) if c is not None)


def _show_node_shapes(editor):
    try:
        import nodegraphprefs
        return nodegraphprefs.showNodeShapes(editor)
    except (ImportError, hou.Error):
        return True


def _shapes(editor):
    """The shapes for ``editor``: none unless it shows the lesson's network."""
    network = _state["network"]
    if not network or _state["hidden"] or editor.pwd() is None or editor.pwd().path() != network:
        return []
    parent = editor.pwd()
    use_shapes = _show_node_shapes(editor)
    shapes = []
    for name, rgb, alpha, fill, pad in _state["marks"]:
        node = parent.node(name)
        if node is None:
            continue
        rect = editor.itemRect(node)
        if pad:
            rect = hou.BoundingRect(rect.min()[0] - pad, rect.min()[1] - pad,
                                    rect.max()[0] + pad, rect.max()[1] + pad)
        if not use_shapes or isinstance(node, _BOX_NODES):
            shapes.append(hou.NetworkShapeBox(rect, hou.Color(rgb), alpha,
                                              fill=fill, screen_space=False))
        else:
            shape = node.userData("nodeshape") or node.type().defaultShape() or "rect"
            shapes.append(hou.NetworkShapeNodeShape(rect, shape, hou.Color(rgb), alpha,
                                                    fill=fill, screen_space=False))
    return shapes


def _safe(editor):
    try:
        return _shapes(editor)
    except (hou.Error, RuntimeError):   # node deleted mid-event, pane closing
        return []


def _editors():
    return [p for p in hou.ui.paneTabs() if p.type() == hou.paneTabType.NetworkEditor]


def push():
    """Draw the current marks now, in every network editor."""
    for pane in _editors():
        try:
            pane.setOverlayShapes(_safe(pane))
        except hou.Error:
            pass


def install():
    """Keep the overlay alive across editor events. Idempotent."""
    import nodegraphbase
    import nodegraphhooks
    if getattr(nodegraphhooks.createEventHandler, _MARKER, False):
        return

    class Action(nodegraphbase.PendingAction):
        def completeAction(self, uievent):
            if _state["network"] is None:
                return True   # uninstalled: let the editor drop this action
            self.editor_updates.setOverlayShapes(_safe(uievent.editor))
            return False

    original = nodegraphhooks.createEventHandler

    def createEventHandler(uievent, pending_actions):
        result = original(uievent, pending_actions)
        if _state["network"] is not None and not any(isinstance(a, Action) for a in pending_actions):
            pending_actions.append(Action())
        return result

    setattr(createEventHandler, _MARKER, True)
    createEventHandler.original = original
    nodegraphhooks.createEventHandler = createEventHandler


def uninstall():
    """Remove the marks and the hook."""
    import nodegraphhooks
    _state["network"], _state["marks"] = None, []
    hook = nodegraphhooks.createEventHandler
    if getattr(hook, _MARKER, False):
        nodegraphhooks.createEventHandler = hook.original
    push()


def _editor_for(network):
    """The network editor to frame in: the current one, moved to ``network`` when needed."""
    editors = _editors()
    if not editors:
        return None
    editor = next((e for e in editors if e.isCurrentTab()), editors[0])
    if editor.pwd() is None or editor.pwd().path() != network.path():
        editor.setPwd(network)
    return editor


def mark(network_path, groups=(), focus=None, nodes=(), frame=True, select=True, frame_group=False):
    """Show one tour state on the network editor. Main thread only.

    groups: [{"id", "nodes": [names], "color": "#rrggbb"}] of the lesson.
    focus:  the id of the open group: filled outlines in its color; other
            groups get faint outlines, which reads as "closed".
    nodes:  the step's nodes: an accent outline around each, outside the group's.
    With nothing to show (focus None, no nodes) the marks are cleared.
    frame frames the step's nodes, or the group without them; frame_group always the group.
    """
    network = hou.node(network_path)
    if network is None:
        raise ValueError("no network %r" % network_path)
    marks = []
    focus_nodes = []
    color_of = {}
    for g in groups:
        rgb = _color(g.get("color") or ACCENT)
        for name in g.get("nodes", []):
            color_of[name] = rgb
        here = g.get("id") == focus
        for name in g.get("nodes", []):
            marks.append((name, rgb, 0.45 if here else 0.12, True, 0.0))
            if here:
                focus_nodes.append(name)
    for name in nodes:
        # dark, bright, dark: the bright line reads on any fill and any background
        marks.append((name, HALO, 0.9, False, PAD - 0.05))
        marks.append((name, _step_color(color_of.get(name)), 1.0, False, PAD))
        marks.append((name, HALO, 0.9, False, PAD + 0.05))
    _state["network"] = network.path() if marks else None
    _state["marks"] = marks
    if marks:
        install()
    editor = _editor_for(network) if (frame or select) else None
    targets = [network.node(n) for n in (focus_nodes if frame_group else (list(nodes) or focus_nodes))]
    targets = [t for t in targets if t is not None]
    if editor and targets and frame:
        rects = [editor.itemRect(t) for t in targets]
        box = hou.BoundingRect(min(r.min()[0] for r in rects), min(r.min()[1] for r in rects),
                               max(r.max()[0] for r in rects), max(r.max()[1] for r in rects))
        box.expand((1.5, 1.0))
        editor.setVisibleBounds(box, transition_time=0.3, max_scale=120, set_center_when_scale_rejected=True)
    if select and nodes:
        picked = [network.node(n) for n in nodes if network.node(n) is not None]
        if picked:
            hou.clearAllSelected()
            for n in picked:
                n.setSelected(True)
    push()
    return {"marks": len(marks), "framed": len(targets)}
