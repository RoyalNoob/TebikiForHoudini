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

On a DOP network a new parm value counts only after the simulation restarts:
Houdini keeps the old result at the frames already simulated. "Before" and
"after" are both recorded at the experiment's "frame", each when the learner
stops there; "after" only once a SimTracker has seen the restart. Without a
"frame", "before" is the frame the learner is at on start. Tebiki never
simulates or resets itself. A solver SOP (Vellum, Pyro, RBD...) works the same
way: it has a DOP network inside.

Parms with an expression or keyframes are refused in v0: setting a value would
destroy the expression, and restore would need more than one value.
"""

import threading

import hou

from tebiki import core

THROTTLE_MS = 300
RESET_PARMS = ("resimulate", "resetsim")   # Reset Simulation; the RBD Bullet Solver SOP has the second


class ExperimentError(RuntimeError):
    pass


def _value(parm, like=None):
    """The value of ``parm``. A menu gives its index, or its name when ``like``, the lesson's value, is a name."""
    text = parm.parmTemplate().type() == hou.parmTemplateType.String or isinstance(like, str)
    return parm.evalAsString() if text else parm.eval()


def _same(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-6
    return str(a) == str(b)


class SimTracker(object):
    """Knows whether a DOP simulation restarted since a parm edit. One per DOP network,
    kept after an experiment ends: its Restore is an edit too. Main thread only."""

    _all = {}  # DOP network path -> SimTracker

    @classmethod
    def of(cls, node):
        """The tracker of the DOP network that DOP node ``node`` is in, or that is inside the
        solver SOP ``node``."""
        dopnet = node.dopNetNode() if isinstance(node, hou.DopNode) else _inner_dopnet(node)
        tracker = cls._all.get(dopnet.path())
        if tracker is None or not tracker._alive():
            tracker = cls._all[dopnet.path()] = cls(dopnet, dopnet if isinstance(node, hou.DopNode) else node)
        return tracker

    def __init__(self, dopnet, owner):
        self.dopnet = dopnet
        self.owner = owner          # the node with the Reset Simulation button
        self.restarted = True       # nothing edited yet: the simulation is good as it is
        self._edit_id = -1
        self.listener = None        # called on each sample, while an experiment runs
        self._polling = False
        owner.addEventCallback((hou.nodeEventType.ParmTupleChanged,), self._on_parm)
        if hou.isUIAvailable():
            hou.playbar.addEventCallback(self._on_playbar)

    def _alive(self):
        try:
            self.dopnet.path()
            return True
        except hou.ObjectWasDeleted:
            if hou.isUIAvailable():
                hou.playbar.removeEventCallback(self._on_playbar)
            return False

    def edited(self):
        """A parm in the network changed: the simulation is out of date until it restarts."""
        self.restarted = False
        self._edit_id = core.dop_solve_id(self.dopnet.simulation())

    def at_start(self):
        sim = self.dopnet.simulation()   # its time is 0 at the start frame, whichever frame that is
        return sim.time() < 0.5 * sim.timestep()

    def up_to_date(self):
        """True when the simulated state is from a run that started after the last edit."""
        return self.restarted and core.dop_solve_id(self.dopnet.simulation()) > self._edit_id

    def sample(self):
        # Until it is solved again, the start frame still has its old state: compare the ids.
        if not self.restarted and self.at_start():
            self.restarted = core.dop_solve_id(self.dopnet.simulation()) > self._edit_id
        if self.listener:
            self.listener()

    def _on_playbar(self, event_type, frame):
        if event_type != hou.playbarEvent.FrameChanged or not self._alive():
            return
        self.sample()   # a playback can pass the start frame between two polls

    def _on_parm(self, parm_tuple=None, **kwargs):
        if parm_tuple is not None and parm_tuple.name() in RESET_PARMS:
            self.restarted = True

    def follow(self, listener):
        """Call ``listener`` on each sample until it is None. After a reset, the viewport simulates
        when it gets to it and no event tells when it is done: so poll. A poll never simulates."""
        self.listener = listener
        if listener and not self._polling and hou.isUIAvailable():
            self._polling = True
            _defer(self._poll, THROTTLE_MS)

    def _poll(self):
        self._polling = False
        if self.listener and self._alive():
            self.sample()
            self.follow(self.listener)


def _inner_dopnet(node):
    """The DOP network inside a solver SOP, or None for any other SOP."""
    if not any(node.parm(p) for p in RESET_PARMS):
        return None
    nets = [n for n in node.allSubChildren()
            if not isinstance(n, hou.DopNode) and n.childTypeCategory() == hou.dopNodeTypeCategory()]
    return min(nets, key=lambda n: n.path().count("/"), default=None)   # helpers are deeper


def solver_of(watch, node):
    """The solver SOP whose simulation decides what ``watch`` shows after a parm edit on ``node``,
    or None. ``node`` below the solver changes only what is done with the finished simulation."""
    if not isinstance(watch, hou.SopNode):
        return None
    # ponytail: the solver nearest to the watch node; with two in a row, a replay restarts both.
    solvers = [n for n in (watch,) + watch.inputAncestors() if _inner_dopnet(n)]
    nearest = max(solvers, key=lambda n: len(n.inputAncestors()), default=None)
    return None if nearest in node.inputAncestors() else nearest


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
        self._sim = None               # SimTracker, on a DOP network
        self._frame = None             # simulation: the frame to compare at
        self._reset = None             # simulation: name of the node with Reset Simulation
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
        is_dop = isinstance(watch, hou.DopNode)
        solver = watch if is_dop else solver_of(watch, node)
        if solver:
            self._start_sim(solver, parm)
        flags = {}
        for child in () if is_dop else network.children():  # DOP: the flags choose what is simulated
            if hasattr(child, "isDisplayFlagSet"):
                # COP nodes have a display flag but no render flag.
                render = getattr(child, "isRenderFlagSet", None)
                flags[child.name()] = (child.isDisplayFlagSet(), bool(render and render()))
        self._saved = {"value": _value(parm, self.spec["from"]), "flags": flags}
        if hasattr(watch, "setDisplayFlag") and not is_dop:
            watch.setDisplayFlag(True)  # plan 4.3: show the experiment's result
        if not _same(self._saved["value"], self.spec["from"]):
            parm.set(self.spec["from"])
            if self._sim:
                self._sim.edited()
        ready = not self._sim or self._sim_ready()
        entry = self.cache.refresh(self.network_path)
        with self._lock:
            self._before = entry["states"].get(self.watch) if ready else None
            self._after = None if self._sim else self._before
            self._observed = _value(parm, self.spec["from"])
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

    def _start_sim(self, solver, parm):
        """Follow the simulation of a DOP node or a solver SOP. Without a "frame" to wait for, the state that is simulated
        now must serve as "before": check it."""
        tracker = SimTracker.of(solver)
        self._reset = tracker.owner.name()
        sim = tracker.dopnet.simulation()
        if "frame" in self.spec:
            tracker.sample()
            self._sim, self._frame = tracker, self.spec["frame"]
            tracker.follow(self._on_sim)
            return
        if not _same(_value(parm, self.spec["from"]), self.spec["from"]):
            raise ExperimentError("set %s to %s, click Reset Simulation on %s, play some frames, then start again"
                                  % (parm.path(), self.spec["from"], tracker.owner.path()))
        tracker.sample()
        if core.dop_solve_id(sim) < 0 or tracker.at_start():
            raise ExperimentError("play the timeline some frames past the start, stop, then start the experiment")
        if not tracker.up_to_date():
            raise ExperimentError("the simulation is out of date: click Reset Simulation on %s, play some frames, "
                                  "then start again" % tracker.owner.path())
        self._sim, self._frame = tracker, core.dop_frame(tracker.dopnet, sim)
        tracker.follow(self._on_sim)

    def _on_sim(self):
        """The simulation moved: record "before" or "after", once each, at the experiment's frame."""
        if self._sim_wants() and self._sim_ready():
            self._observe()

    def _sim_wants(self):
        """What to record next: "before" (the parm is at "from"), "after" (it is not), or None."""
        with self._lock:
            if self._status != "running":
                return None
            at_from = _same(self._observed, self.spec["from"])
            if self._before is None:
                return "before" if at_from else None
            return "after" if self._after is None and not at_from else None

    def _sim_ready(self):
        # During playback the scene is a frame ahead, and reading the objects moves the
        # simulation to it: wait until the learner stops.
        if hou.isUIAvailable() and hou.playbar.isPlaying():
            return False
        dopnet = self._sim.dopnet
        node = hou.node(self.network_path).node(self.watch)
        # The refresh cooks a SOP at the scene's frame, so that must be the frame too.
        return (node is not None and (isinstance(node, hou.DopNode) or hou.frame() == self._frame)
                and core.dop_frame(dopnet, dopnet.simulation()) == self._frame
                and self._sim.up_to_date())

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
        if self._sim:
            self._sim.follow(None)
            if self._saved is not None and not _same(_value(parm, self.spec["from"]), self._saved["value"]):
                self._sim.edited()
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
        if self._sim:
            self._sim.edited()
            with self._lock:
                self._after = None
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
        with self._lock:
            self._observed = _value(parm, self.spec["from"])
        wants = self._sim_wants() if self._sim else "after"
        if self._sim and not self._sim_ready():
            wants = None
        entry = self.cache.refresh(self.network_path) if wants else None
        with self._lock:
            if wants == "before":
                self._before = entry["states"].get(self.watch)
            elif wants:
                self._after = entry["states"].get(self.watch)
            self._serial += 1

    # ---- any thread --------------------------------------------------------
    def state(self):
        """JSON-ready state. Never cooks."""
        with self._lock:
            reached = self._observed is not None and _near(self._observed, self.spec["from"], self.spec["to"])
            # 6 digits drop the float noise of a parm, so an unchanged value equals the lesson's "from".
            observed = float("%.6g" % self._observed) if isinstance(self._observed, float) else self._observed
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
                "frame": self._frame,
                "reset": self._reset,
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
    if state.get("kind") == "dop":
        return {"kind": "dop", "summary": state["summary"], "objects": state["objects"],
                "data": [d["data"] for d in state["data"]]}
    if state.get("kind") == "lop":
        return {"kind": "lop", "summary": state["summary"],
                "added": [p["path"] for p in state["added"]], "removed": state["removed"],
                "modified": [p["path"] for p in state["modified"]]}
    return {"points": state["points"], "prims": state["prims"], "vertices": state["vertices"],
            "added": state["added"], "removed": state["removed"], "values": state.get("values"),
            "bounds": state.get("bounds")}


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
