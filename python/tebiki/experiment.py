"""Parm-change experiment: predict, act, observe, restore (plan section 4.2).

The learner changes the parm in Houdini. Tebiki only watches, compares, and
at the end restores the values it saved. Restore never uses Houdini undo.

Flow:
    exp = Experiment(network_path, step_experiment)
    exp.start()      # main thread: save parm + flags, show the watch node, record "before"
    ...learner edits the parm in Houdini...  (a ParmTupleChanged callback calls on_change)
    exp.state()      # never cooks; for the HTTP handler
    exp.restore()    # main thread: put back parm value and flags, remove the callback

On a TOP network the result exists only after the learner cooks it. The
experiment refreshes after each PDG cook; it never cooks or generates itself.

Parms with an expression or keyframes are refused in v0: setting a value would
destroy the expression, and restore would need more than one value.
"""

import threading

import hou

from tebiki import core

THROTTLE_MS = 300


class ExperimentError(RuntimeError):
    pass


def _value(parm):
    return parm.evalAsString() if parm.parmTemplate().type() == hou.parmTemplateType.String else parm.eval()


def _same(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-6
    return str(a) == str(b)


class Experiment(object):
    def __init__(self, network_path, spec, cache=None):
        if spec.get("kind") != "parm":
            raise ExperimentError("v0 supports only kind 'parm', got %r" % spec.get("kind"))
        self.network_path = network_path
        self.spec = spec
        self.cache = cache or core.cache
        self._lock = threading.Lock()
        self._status = "idle"          # idle, running, restored
        self._saved = None
        self._observed = None          # last value seen on the parm
        self._before = None            # attribute state of the node at start
        self._after = None
        self._serial = 0
        self._refresh_pending = False
        self._node = None
        # The node to display and count: "watch", or the experiment node. A control
        # null drives the parm; the result shows on the output node.
        self.watch = spec.get("watch") or spec["node"]

    # ---- main thread -------------------------------------------------------
    def _parm(self):
        node = hou.node(self.network_path).node(self.spec["node"])
        if node is None:
            raise ExperimentError("node %r not found in %s" % (self.spec["node"], self.network_path))
        parm = node.parm(self.spec["parm"])
        if parm is None:
            raise ExperimentError("parm %r not found on %s" % (self.spec["parm"], node.path()))
        return node, parm

    def start(self):
        node, parm = self._parm()
        if parm.keyframes() or _has_expression(parm):
            raise ExperimentError("%s has an expression or keyframes; v0 cannot restore it" % parm.path())
        network = node.parent()
        watch = network.node(self.watch)
        if watch is None:
            raise ExperimentError("watch node %r not found in %s" % (self.watch, network.path()))
        if isinstance(watch, hou.DopNode):
            raise ExperimentError("experiments on a DOP network are not supported yet")
        flags = {}
        for child in network.children():
            if hasattr(child, "isDisplayFlagSet"):
                # COP nodes have a display flag but no render flag.
                render = getattr(child, "isRenderFlagSet", None)
                flags[child.name()] = (child.isDisplayFlagSet(), bool(render and render()))
        self._saved = {"value": _value(parm), "flags": flags}
        if hasattr(watch, "setDisplayFlag"):
            watch.setDisplayFlag(True)  # plan 4.3: show the experiment's result
        if not _same(self._saved["value"], self.spec["from"]):
            parm.set(self.spec["from"])
        entry = self.cache.refresh(self.network_path)
        with self._lock:
            self._before = entry["states"].get(self.watch)
            self._after = self._before
            self._observed = _value(parm)
            self._status = "running"
            self._serial += 1
        self._node = node
        node.addEventCallback((hou.nodeEventType.ParmTupleChanged,), self._on_event)
        # A TOP result exists only after the learner cooks: refresh when a cook ends.
        # Tebiki itself never cooks a TOP network.
        self._pdg = None
        if isinstance(watch, hou.TopNode):
            import pdg
            context = watch.getPDGGraphContext()
            self._pdg = (context, context.addEventHandler(self._on_pdg_cook, pdg.EventType.CookComplete))

    def restore(self):
        node, parm = self._parm()
        try:
            node.removeEventCallback((hou.nodeEventType.ParmTupleChanged,), self._on_event)
        except hou.OperationFailed:
            pass
        if getattr(self, "_pdg", None):
            context, handler = self._pdg
            context.removeEventHandler(handler)
            self._pdg = None
        if self._saved is not None:
            parm.set(self._saved["value"])
            network = node.parent()
            for name, (display, render) in self._saved["flags"].items():
                child = network.node(name)
                if child is None:
                    continue
                if display:
                    child.setDisplayFlag(True)
                if render:
                    child.setRenderFlag(True)
        with self._lock:
            self._status = "restored"
            self._serial += 1

    def _on_event(self, node=None, event_type=None, parm_tuple=None, **kwargs):
        if parm_tuple is not None and self.spec["parm"] not in [p.name() for p in parm_tuple]:
            return
        self._schedule()

    def _on_pdg_cook(self, event=None):
        """A PDG event, maybe on a PDG thread: go to the main thread first."""
        _main_thread(self._schedule)

    def _schedule(self):
        with self._lock:
            if self._refresh_pending:
                return
            self._refresh_pending = True
        _defer(self._observe, THROTTLE_MS)

    def _observe(self):
        """Throttled: read the parm, refresh the cache once (cooks), record 'after'."""
        with self._lock:
            self._refresh_pending = False
            if self._status != "running" or hou.node(self.network_path) is None:
                return
        _, parm = self._parm()
        entry = self.cache.refresh(self.network_path)
        with self._lock:
            self._observed = _value(parm)
            self._after = entry["states"].get(self.watch)
            self._serial += 1

    # ---- any thread --------------------------------------------------------
    def state(self):
        """JSON-ready state. Never cooks."""
        with self._lock:
            reached = self._observed is not None and _near(self._observed, self.spec["from"], self.spec["to"])
            observed = round(self._observed, 3) if isinstance(self._observed, float) else self._observed
            return {
                "status": self._status,
                "serial": self._serial,
                "node": self.spec["node"],
                "watch": self.watch,
                "parm": self.spec["parm"],
                "from": self.spec["from"],
                "to": self.spec["to"],
                "predict": self.spec.get("predict", ""),
                "observed": observed,
                "reached": reached,
                "before": _counts(self._before),
                "after": _counts(self._after),
            }


def _near(value, start, target):
    """True when ``value`` is at the target. Float parms set with a slider rarely
    land exactly on it, so allow 5% of the experiment's range."""
    if isinstance(value, (int, float)) and isinstance(target, (int, float)) and isinstance(start, (int, float)):
        if isinstance(value, int) and isinstance(target, int):
            return value == target
        return abs(value - target) <= max(1e-6, 0.05 * abs(target - start))
    return _same(value, target)


def _counts(state):
    if not state or "error" in state:
        return state
    if state.get("kind") == "cop":
        first = state["outputs"][0] if state["outputs"] else {}
        return {"kind": "cop", "summary": state["summary"], "changes": state["changes"],
                "stats": first.get("stats")}
    if state.get("kind") == "top":
        return {"kind": "top", "summary": state["summary"], "count": state["count"],
                "added": state["added"], "removed": state["removed"]}
    if state.get("kind") == "lop":
        return {"kind": "lop", "summary": state["summary"],
                "added": [p["path"] for p in state["added"]], "removed": state["removed"],
                "modified": [p["path"] for p in state["modified"]]}
    return {"points": state["points"], "prims": state["prims"], "vertices": state["vertices"],
            "added": state["added"], "removed": state["removed"], "values": state.get("values")}


def _has_expression(parm):
    try:
        parm.expression()
        return True
    except hou.OperationFailed:
        return False


def _main_thread(fn):
    """Run ``fn`` on Houdini's main thread. Without a UI, run it now."""
    if not hou.isUIAvailable():
        fn()
        return
    import hdefereval
    hdefereval.executeDeferred(fn)


def _defer(fn, ms):
    """Run ``fn`` on the main thread after ``ms``. Without a UI, run it now."""
    if not hou.isUIAvailable():
        fn()
        return
    from PySide6 import QtCore
    QtCore.QTimer.singleShot(ms, fn)
