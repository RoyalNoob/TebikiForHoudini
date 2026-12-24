"""Houdini test for tebiki.core and tebiki.export. Run with hython:

    hython tests/hou_test_core.py
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "python"))

import hou  # noqa: E402

from tebiki import core as C  # noqa: E402
from tebiki import export as E  # noqa: E402


class CoreTests(unittest.TestCase):
    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        geo = hou.node("/obj").createNode("geo", "geo1")
        self.grid = geo.createNode("grid")
        self.scatter = geo.createNode("scatter")
        self.scatter.setFirstInput(self.grid)
        wrangle = geo.createNode("attribwrangle")
        wrangle.setFirstInput(self.scatter)
        wrangle.parm("snippet").set('f@speed = 1; setpointgroup(0, "fast", @ptnum, 1);')
        delete = geo.createNode("attribdelete")
        delete.setFirstInput(wrangle)
        delete.parm("ptdel").set("speed")
        delete.setDisplayFlag(True)
        self.cache = C.AttributeStateCache()

    def test_added_and_removed(self):
        states = self.cache.refresh("/obj/geo1")["states"]
        self.assertEqual(states["attribwrangle1"]["added"]["attributes"]["point"], ["speed"])
        self.assertEqual(states["attribwrangle1"]["added"]["groups"]["point"], ["fast"])
        self.assertEqual(states["attribdelete1"]["removed"]["attributes"]["point"], ["speed"])
        self.assertEqual(states["scatter1"]["delta"]["points"], 900)

    def test_values(self):
        geo = hou.node("/obj/geo1")
        vals = geo.createNode("attribwrangle", "vals")
        vals.setFirstInput(self.grid)  # 100 points
        vals.parm("snippet").set('f@speed = @ptnum; s@tag = @ptnum % 2 ? "odd" : "even"; '
                                 'f[]@arr = array(1.0); setdetailattrib(0, "total", 7);')
        values = self.cache.refresh("/obj/geo1")["states"]["vals"]["values"]
        self.assertEqual(values["point"]["speed"], {"min": [0], "max": [99], "mean": [49.5]})
        self.assertEqual(values["point"]["tag"], {"unique": 2})
        self.assertEqual(values["point"]["P"]["mean"], [0, 0, 0])  # float noise rounded away
        self.assertNotIn("arr", values["point"])
        self.assertEqual(values["detail"]["total"], {"value": [7]})

    def test_cache_and_staleness(self):
        first = self.cache.refresh("/obj/geo1")
        self.assertIs(self.cache.refresh("/obj/geo1"), first)
        self.assertEqual(self.cache.compute_count, 1)
        self.assertFalse(self.cache.is_stale("/obj/geo1"))

        self.scatter.parm("npts").set(500)
        self.assertTrue(self.cache.is_stale("/obj/geo1"))
        self.assertEqual(self.cache.snapshot("/obj/geo1")["serial"], first["serial"])
        self.assertTrue(self.scatter.needsToCook(), "snapshot/is_stale must not cook")

        self.assertEqual(self.cache.refresh("/obj/geo1")["states"]["scatter1"]["points"], 500)
        self.scatter.setName("scatterPts")
        self.assertTrue(self.cache.is_stale("/obj/geo1"))

    def test_export(self):
        ex = E.export_network("/obj/geo1", with_attributes=True)
        json.dumps(ex)
        self.assertEqual([n["name"] for n in ex["nodes"]],
                         ["grid1", "scatter1", "attribwrangle1", "attribdelete1"])
        self.assertEqual(ex["nodes"][1]["inputs"][0]["from"], "grid1")


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        from tebiki import experiment
        self.X = experiment
        hou.hipFile.clear(suppress_save_prompt=True)
        geo = hou.node("/obj").createNode("geo", "geo1")
        grid = geo.createNode("grid")
        self.scatter = geo.createNode("scatter")
        self.scatter.setFirstInput(grid)
        self.scatter.parm("npts").set(321)
        self.out = geo.createNode("null")
        self.out.setFirstInput(self.scatter)
        self.out.setDisplayFlag(True)
        self.spec = {"kind": "parm", "node": "scatter1", "parm": "npts", "from": 200, "to": 1000}

    def test_cycle(self):
        exp = self.X.Experiment("/obj/geo1", self.spec, cache=C.AttributeStateCache())
        exp.start()
        self.assertTrue(self.scatter.isDisplayFlagSet())
        self.assertEqual(exp.state()["observed"], 200)
        self.scatter.parm("npts").set(1000)  # the learner's action
        state = exp.state()
        self.assertTrue(state["reached"])
        self.assertEqual((state["before"]["points"], state["after"]["points"]), (200, 1000))
        self.assertIn("P", state["before"]["values"]["point"])  # values travel with before/after
        self.assertIn("P", state["after"]["values"]["point"])
        exp.restore()
        self.assertEqual(self.scatter.parm("npts").eval(), 321)
        self.assertTrue(self.out.isDisplayFlagSet())
        serial = exp.state()["serial"]
        self.scatter.parm("npts").set(5)
        self.assertEqual(exp.state()["serial"], serial, "callback must be removed")

    def test_slider_tolerance(self):
        spec = {"kind": "parm", "node": "grid1", "parm": "sizex", "from": 10.0, "to": 20.0}
        exp = self.X.Experiment("/obj/geo1", spec, cache=C.AttributeStateCache())
        exp.start()
        hou.node("/obj/geo1/grid1").parm("sizex").set(20.3)
        self.assertTrue(exp.state()["reached"])
        hou.node("/obj/geo1/grid1").parm("sizex").set(25.0)
        self.assertFalse(exp.state()["reached"])
        exp.restore()

    def test_watch_node(self):
        """A control parm drives the network; the result is displayed and counted on "watch"."""
        self.out.setDisplayFlag(False)
        self.scatter.setDisplayFlag(True)
        spec = dict(self.spec, watch="null1")
        exp = self.X.Experiment("/obj/geo1", spec, cache=C.AttributeStateCache())
        exp.start()
        self.assertTrue(self.out.isDisplayFlagSet())
        self.scatter.parm("npts").set(1000)
        state = exp.state()
        self.assertEqual(state["watch"], "null1")
        self.assertEqual((state["before"]["points"], state["after"]["points"]), (200, 1000))
        exp.restore()
        self.assertTrue(self.scatter.isDisplayFlagSet())

    def test_menu_by_name(self):
        grid = hou.node("/obj/geo1/grid1")
        names = grid.parm("surftype").menuItems()
        grid.parm("surftype").set(names[1])
        spec = {"kind": "parm", "node": "grid1", "parm": "surftype", "from": names[0], "to": names[2]}
        exp = self.X.Experiment("/obj/geo1", spec, cache=C.AttributeStateCache())
        exp.start()
        self.assertEqual(exp.state()["observed"], names[0])
        grid.parm("surftype").set(2)
        self.assertTrue(exp.state()["reached"])
        exp.restore()
        self.assertEqual(grid.parm("surftype").evalAsString(), names[1])

    def test_refuses_expression(self):
        self.scatter.parm("npts").setExpression("$F*10")
        with self.assertRaises(self.X.ExperimentError):
            self.X.Experiment("/obj/geo1", self.spec).start()


class CopTests(unittest.TestCase):
    """Copernicus networks: per-node layer state, its changes, and an experiment."""

    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        self.cop = hou.node("/obj").createNode("copnet", "cops")
        noise = self.cop.createNode("fractalnoise", "noise")
        rgb = self.cop.createNode("monotorgb", "rgb")
        rgb.setInput(0, noise)
        self.shrink = self.cop.createNode("resample", "shrink")
        self.shrink.setInput(0, rgb)
        self.shrink.parm("scale").set(0.5)
        self.out = self.cop.createNode("null", "OUT")
        self.out.setInput(0, self.shrink)
        self.out.setDisplayFlag(True)
        self.cop.createNode("blur", "orphan")  # no input: a cook error
        self.cache = C.AttributeStateCache()

    def test_states(self):
        states = self.cache.refresh("/obj/cops")["states"]
        self.assertEqual(states["noise"]["summary"], "1024×1024 Mono")
        self.assertEqual(states["noise"]["changes"], [])
        self.assertEqual(states["rgb"]["changes"], ["Mono → RGB"])
        self.assertEqual(states["rgb"]["outputs"][0]["channels"], 3)
        self.assertEqual(states["shrink"]["changes"], ["1024×1024 → 512×512"])
        self.assertEqual(states["OUT"]["summary"], "512×512 RGB")
        st = states["rgb"]["outputs"][0]["stats"]
        self.assertEqual(len(st["min"]), 3)
        self.assertTrue(all(lo <= m <= hi for lo, m, hi in zip(st["min"], st["mean"], st["max"])))
        self.assertIn("error", states["orphan"])
        json.dumps(E.export_network("/obj/cops", with_attributes=True))

    def test_cache_and_staleness(self):
        self.cache.refresh("/obj/cops")
        self.assertFalse(self.cache.is_stale("/obj/cops"))
        self.shrink.parm("scale").set(0.25)
        self.assertTrue(self.cache.is_stale("/obj/cops"))
        self.assertEqual(self.cache.refresh("/obj/cops")["states"]["OUT"]["summary"], "256×256 RGB")

    def test_experiment(self):
        """COP nodes have a display flag but no render flag."""
        from tebiki import experiment
        spec = {"kind": "parm", "node": "shrink", "parm": "scale", "from": 0.5, "to": 0.25, "watch": "OUT"}
        exp = experiment.Experiment("/obj/cops", spec, cache=self.cache)
        exp.start()
        self.shrink.parm("scale").set(0.25)
        state = exp.state()
        self.assertTrue(state["reached"])
        self.assertEqual((state["before"]["summary"], state["after"]["summary"]), ("512×512 RGB", "256×256 RGB"))
        exp.restore()
        self.assertEqual(self.shrink.parm("scale").eval(), 0.5)
        self.assertTrue(self.out.isDisplayFlagSet())


class LopTests(unittest.TestCase):
    """Solaris networks: prims added, removed and modified per node, and an experiment."""

    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        stage = hou.node("/stage")
        box = stage.createNode("cube", "box")
        ball = stage.createNode("sphere", "ball")
        scene = stage.createNode("merge", "scene")
        scene.setInput(0, box)
        scene.setInput(1, ball)
        mats = stage.createNode("materiallibrary", "materials")
        mats.setInput(0, scene)
        mats.createNode("mtlxstandard_surface", "red")
        self.assign = stage.createNode("assignmaterial", "assign")
        self.assign.setInput(0, mats)
        self.assign.parm("primpattern1").set("/ball")
        self.assign.parm("matspecpath1").set("/materials/red")
        self.prune = stage.createNode("prune", "prune")
        self.prune.setInput(0, self.assign)
        self.prune.parm("primpattern1").set("/box")
        self.prune.parm("method").set("deactivate")
        out = stage.createNode("null", "OUT")
        out.setInput(0, self.prune)
        out.setDisplayFlag(True)
        stage.createNode("assignmaterial", "orphan")  # no input: a cook error
        self.cache = C.AttributeStateCache()

    def paths(self, state, key):
        return [p if isinstance(p, str) else p["path"] for p in state[key]]

    def test_states(self):
        states = self.cache.refresh("/stage")["states"]
        self.assertEqual(self.paths(states["box"], "added"), ["/box"])
        self.assertEqual(states["box"]["summary"], "1 prim")
        for name in ("scene", "OUT"):  # pass-through nodes change no prim
            self.assertEqual((states[name]["added"], states[name]["removed"], states[name]["modified"]),
                             ([], [], []), name)
        self.assertIn("/materials/red", self.paths(states["materials"], "added"))
        self.assertEqual(self.paths(states["assign"], "modified"), ["/ball"])
        self.assertEqual(states["prune"]["removed"], ["/box"])
        self.assertIn("error", states["orphan"])
        json.dumps(E.export_network("/stage", with_attributes=True))

    def test_experiment(self):
        from tebiki import experiment
        spec = {"kind": "parm", "node": "assign", "parm": "primpattern1", "from": "/ball", "to": "/box"}
        exp = experiment.Experiment("/stage", spec, cache=self.cache)
        exp.start()
        self.assign.parm("primpattern1").set("/box")
        state = exp.state()
        self.assertTrue(state["reached"])
        self.assertEqual((state["before"]["modified"], state["after"]["modified"]), (["/ball"], ["/box"]))
        exp.restore()
        self.assertEqual(self.assign.parm("primpattern1").eval(), "/ball")


class TopTests(unittest.TestCase):
    """TOP networks: work items read as they are. Tebiki never cooks a TOP network."""

    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        self.top = hou.node("/obj").createNode("topnet", "tops")
        self.start = self.top.createNode("genericgenerator", "start")
        self.start.parm("itemcount").set(1)
        self.wedge = self.top.createNode("wedge", "wedge")
        self.wedge.setInput(0, self.start)
        self.wedge.parm("wedgecount").set(3)
        self.collect = self.top.createNode("waitforall", "collect")
        self.collect.setInput(0, self.wedge)
        self.collect.setDisplayFlag(True)
        self.cache = C.AttributeStateCache()

    def test_never_cooks(self):
        states = self.cache.refresh("/obj/tops")["states"]
        self.assertEqual(states["wedge"]["summary"], "0 items (not cooked)")
        E.export_network("/obj/tops", with_attributes=True)
        self.assertEqual([n.cookCount() for n in (self.start, self.wedge, self.collect)], [0, 0, 0])
        self.assertNotIn("localscheduler", states)

    def test_states_after_cook(self):
        self.cache.refresh("/obj/tops")
        self.collect.cookWorkItems(block=True)  # the learner's cook
        self.assertTrue(self.cache.is_stale("/obj/tops"))
        states = self.cache.refresh("/obj/tops")["states"]
        self.assertEqual(states["wedge"]["summary"], "3 items · 3 cooked")
        self.assertIn("wedgeindex", states["wedge"]["added"])
        self.assertEqual(len(states["wedge"]["items"][0]["from"]), 1)
        self.assertTrue(states["wedge"]["items"][0]["from"][0].startswith("start_"))
        self.assertEqual(states["collect"]["added"], ["partitionsize"])
        part = states["collect"]["items"][0]
        self.assertTrue(part["partition"])
        self.assertEqual(len(part["from"]), 3)
        json.dumps(states)

    def test_experiment_refreshes_after_cook(self):
        from tebiki import experiment
        self.collect.cookWorkItems(block=True)
        spec = {"kind": "parm", "node": "wedge", "parm": "wedgecount", "from": 3, "to": 5, "watch": "collect"}
        exp = experiment.Experiment("/obj/tops", spec, cache=self.cache)
        exp.start()
        self.addCleanup(exp.restore)
        self.assertEqual(exp.state()["before"]["count"], 1)
        cooks = [n.cookCount() for n in (self.start, self.wedge, self.collect)]
        self.wedge.parm("wedgecount").set(5)  # the old items stay until the learner cooks
        self.assertEqual([n.cookCount() for n in (self.start, self.wedge, self.collect)], cooks,
                         "the experiment must not cook")
        serial = exp.state()["serial"]
        self.collect.cookWorkItems(block=True)  # the learner cooks; the experiment hears it
        import time
        for _ in range(100):  # PDG sends CookComplete from its own thread, after the cook returns
            if exp.state()["serial"] > serial:
                break
            time.sleep(0.05)
        self.assertEqual(self.cache.snapshot("/obj/tops")["states"]["wedge"]["count"], 5)
        self.assertEqual(exp.state()["after"]["count"], 1)
        exp.restore()
        self.assertEqual(self.wedge.parm("wedgecount").eval(), 3)


class CodeTests(unittest.TestCase):
    """Code parms in the export, and step lines checked against them."""

    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        self.geo = hou.node("/obj").createNode("geo", "geo1")
        grid = self.geo.createNode("grid")
        self.wrangle = self.geo.createNode("attribwrangle", "shade")
        self.wrangle.setFirstInput(grid)
        self.wrangle.parm("snippet").set('// `$HIP` stays as written\nf@speed = 1;\nv@Cd = {1, 0, 0};')
        self.cl = self.geo.createNode("opencl", "kernel")
        self.cl.setFirstInput(self.wrangle)
        self.cl.parm("kernelcode").set("kernel void k() {}\n")

    def test_export_code(self):
        nodes = {n["name"]: n for n in E.export_network("/obj/geo1")["nodes"]}
        self.assertEqual(nodes["shade"]["code"], [{"parm": "snippet", "lang": "vex",
                                                   "text": self.wrangle.parm("snippet").unexpandedString()}])
        self.assertIn("`$HIP`", nodes["shade"]["code"][0]["text"])  # never expanded
        self.assertEqual([c["parm"] for c in nodes["kernel"]["code"]], ["kernelcode"])  # not generatedcode
        self.assertEqual(nodes["kernel"]["code"][0]["lang"], "opencl")
        self.assertNotIn("code", nodes["grid1"])
        self.assertEqual(self.wrangle.cookCount(), 0, "reading code must not cook")

    def test_check_lines(self):
        import tempfile
        from tebiki import scene
        lesson = {"schema": 1, "network": "/obj/geo1", "source": {"hip": "scene.hip"},
                  "groups": [{"id": "g", "title": "", "nodes": ["grid1", "shade", "kernel"],
                              "source": "manual", "status": "accepted"}],
                  "steps": [{"group": "g", "nodes": ["shade"], "lines": [2, 3]},
                            {"group": "g", "nodes": ["shade"], "lines": [2, 9]},
                            {"group": "g", "nodes": ["grid1"], "lines": [1, 1]}]}
        with tempfile.TemporaryDirectory() as folder:
            hou.hipFile.save(os.path.join(folder, "scene.hip").replace("\\", "/"))
            errors, warnings = scene.check_scene(os.path.join(folder, "lesson.json"), lesson)
            hou.hipFile.clear(suppress_save_prompt=True)
        line_warnings = [w for w in warnings if "lines" in w]
        self.assertEqual(len(line_warnings), 2, warnings)
        self.assertIn("steps[1] lines 2-9: shade/snippet has only 3 lines", line_warnings)
        self.assertIn("steps[2] lines: node 'grid1' has no code", line_warnings)


class SceneCheckTests(unittest.TestCase):
    def test_check_scene(self):
        import tempfile
        from tebiki import scene
        hou.hipFile.clear(suppress_save_prompt=True)
        geo = hou.node("/obj").createNode("geo", "geo1")
        grid = geo.createNode("grid")
        scatter = geo.createNode("scatter")
        scatter.setFirstInput(grid)
        scatter.parm("npts").set(321)
        grid.parm("sizex").setExpression("$F")
        broken = geo.createNode("attribwrangle", "broken")
        broken.parm("snippet").set("this is not vex;")
        box = geo.createNetworkBox()
        box.addNode(grid)
        box.addNode(broken)
        lesson = {"schema": 1, "network": "/obj/geo1", "source": {"hip": "scene.hip"},
                  "groups": [{"id": "g", "title": "", "nodes": ["grid1", "scatter1"],
                              "source": "networkbox", "status": "accepted"}],
                  "steps": [{"group": "g", "nodes": ["gone1"]},
                            {"group": "g", "experiment": {"kind": "parm", "node": "scatter1", "parm": "npts",
                                                          "from": 200, "to": 500}},
                            {"group": "g", "experiment": {"kind": "parm", "node": "scatter1", "parm": "nope",
                                                          "from": 1, "to": 2}},
                            {"group": "g", "experiment": {"kind": "parm", "node": "grid1", "parm": "sizex",
                                                          "from": 1, "to": 2}}]}
        with tempfile.TemporaryDirectory() as folder:
            hou.hipFile.save(os.path.join(folder, "scene.hip").replace("\\", "/"))
            hou.hipFile.clear(suppress_save_prompt=True)
            errors, warnings = scene.check_scene(os.path.join(folder, "lesson.json"), lesson)
            hou.hipFile.clear(suppress_save_prompt=True)
        text = "\n".join(errors + warnings)
        self.assertEqual(len(errors), 3, errors)  # gone1, parm nope, sizex expression
        self.assertTrue(any("gone1" in e for e in errors))
        self.assertTrue(any("nope" in e for e in errors))
        self.assertTrue(any("sizex" in e and "expression" in e for e in errors))
        self.assertIn("'broken' has cook errors", text)
        self.assertIn("'from' is 200, the scene has 321", text)
        self.assertIn("not in box", text)       # scatter1 is outside the box
        self.assertIn("also has: broken", text)


class ServerTests(unittest.TestCase):
    def test_own_server_beside_another_tool(self):
        """Another tool (such as the fxhoudini MCP) started a web server first, on
        another port: Tebiki still gets its own on 8100, and the other one keeps working."""
        import hwebserver
        import urllib.request
        from tebiki import host
        hwebserver.urlHandler("/other")(lambda request: hwebserver.Response("other"))
        hwebserver.run(port=8105, in_background=True)
        self.assertEqual(host.start_server(8100), "http://127.0.0.1:8100/walk/")
        with urllib.request.urlopen("http://127.0.0.1:8105/other", timeout=2) as r:
            self.assertEqual(r.read(), b"other")


class SolverSopTests(unittest.TestCase):
    """A simulation inside a solver SOP: "after" counts only once the solver has replayed."""

    @classmethod
    def setUpClass(cls):
        hou.hipFile.clear(suppress_save_prompt=True)
        geo = cls.geo = hou.node("/obj").createNode("geo", "cloth")
        grid = geo.createNode("grid")
        grid.parmTuple("rows").set((4,)), grid.parmTuple("cols").set((4,))
        cls.cloth = geo.createNode("vellumconstraints", "cloth1")
        cls.cloth.parm("constrainttype").set("cloth")
        cls.cloth.setInput(0, grid)
        cls.solver = geo.createNode("vellumsolver", "solver1")
        cls.solver.setInput(0, cls.cloth, 0)
        cls.solver.setInput(1, cls.cloth, 1)
        cls.lift = geo.createNode("xform", "lift")
        cls.lift.setInput(0, cls.solver)

    def step(self, *frames):
        from tebiki import experiment
        for f in frames:
            hou.setFrame(f)
            self.lift.cook()
            experiment.SimTracker.of(self.solver).sample()

    def start(self, node, parm, start, to, **spec):
        from tebiki import experiment
        spec = dict({"kind": "parm", "node": node.name(), "parm": parm, "from": start, "to": to, "watch": "lift"}, **spec)
        exp = experiment.Experiment(self.geo.path(), spec, cache=C.AttributeStateCache())
        exp.start()
        self.addCleanup(exp.restore)
        return exp

    def height(self, exp, when):
        state = exp.state()[when]
        return state and state["bounds"]["center"][1]

    def test_after_waits_for_a_replay(self):
        self.step(1)
        exp = self.start(self.solver, "gravityy", -9.80665, 0, frame=6)
        self.assertEqual((exp.state()["before"], exp.state()["reset"]), (None, "solver1"))
        self.step(*range(1, 6))
        self.assertIsNone(exp.state()["before"], "not at the frame yet")
        self.step(6)
        fell = self.height(exp, "before")
        self.assertLess(fell, -0.01)
        self.solver.parm("gravityy").set(0)
        self.step(6)
        self.assertIsNone(exp.state()["after"], "a mix of the old and the new result")
        self.step(*range(1, 7))
        self.assertAlmostEqual(self.height(exp, "after"), 0, 5)
        exp.restore()
        # After Restore the solver still has the edited result.
        exp = self.start(self.solver, "gravityy", -9.80665, 0, frame=6)
        self.assertIsNone(exp.state()["before"])
        self.step(*range(1, 7))
        self.assertAlmostEqual(self.height(exp, "before"), fell, 5)

    def test_reset_simulation_and_upstream_parm(self):
        self.step(*range(1, 7))
        self.solver.parm("resimulate").pressButton()
        exp = self.start(self.cloth, "bendstiffness", self.cloth.parm("bendstiffness").eval(), 5, frame=6)
        self.step(6)
        self.assertIsNotNone(exp.state()["before"])
        self.cloth.parm("bendstiffness").set(5)
        self.step(6)
        self.assertIsNone(exp.state()["after"])
        self.solver.parm("resimulate").pressButton()      # the viewport simulates to the current frame
        self.step(6)
        self.assertIsNotNone(exp.state()["after"])

    def test_parm_below_the_solver_shows_at_once(self):
        self.step(1, 2)
        exp = self.start(self.lift, "ty", 0, 3)
        self.assertIsNone(exp.state()["frame"])
        self.lift.parm("ty").set(3)
        self.assertAlmostEqual(self.height(exp, "after") - self.height(exp, "before"), 3, 2)

    def test_solver_is_found(self):
        from tebiki import experiment
        self.assertEqual(experiment.solver_of(self.lift, self.cloth), self.solver)
        self.assertIsNone(experiment.solver_of(self.cloth, self.cloth))
        for kind in ("rbdbulletsolver", "pyrosolver", "flipsolver", "mpmsolver", "solver"):
            node = self.geo.createNode(kind)
            self.assertEqual(experiment.solver_of(node, node), node)
            self.assertEqual(experiment.SimTracker.of(node).owner, node)
            node.destroy()


class DopTests(unittest.TestCase):
    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        box = hou.node("/obj").createNode("geo", "geo1").createNode("box")
        self.dop = hou.node("/obj").createNode("dopnet", "sim")
        self.rock = self.dop.createNode("rbdobject", "rock")
        self.rock.parm("soppath").set(box.path())
        self.solver = self.dop.createNode("rbdsolver", "solver")
        self.solver.setInput(0, self.rock)
        self.grav = self.dop.createNode("gravity", "grav")
        self.grav.setInput(0, self.solver)
        self.dop.node("file_output").setInput(0, self.grav)
        self.cache = C.AttributeStateCache()

    def play(self, first, last):
        for f in range(first, last + 1):
            hou.setFrame(f)
            self.dop.simulation().objects()  # what a viewport does: simulates to this frame

    def test_never_simulates(self):
        hou.setFrame(10)
        states = self.cache.refresh("/obj/sim")["states"]
        self.assertEqual(states["grav"]["summary"], "not simulated")
        E.export_network("/obj/sim", with_attributes=True)
        self.assertEqual((self.grav.cookCount(), self.dop.simulation().memoryUsage()), (0, 0))
        hou.setFrame(1)
        self.play(1, 3)
        hou.setFrame(20)
        time, cooks = self.dop.simulation().time(), self.grav.cookCount()
        state = self.cache.refresh("/obj/sim")["states"]["grav"]
        E.export_network("/obj/sim", with_attributes=True)
        self.assertEqual((self.dop.simulation().time(), self.grav.cookCount()), (time, cooks))
        self.assertEqual(state["frame"], 3)
        self.assertTrue(hou.simulationEnabled())

    def test_simulation_switch_is_kept(self):
        hou.setSimulationEnabled(False)
        try:
            self.cache.refresh("/obj/sim")
            self.assertFalse(hou.simulationEnabled())
        finally:
            hou.setSimulationEnabled(True)

    def test_objects_and_data_per_node(self):
        self.dop.parm("startframe").set(5)
        self.play(5, 7)
        states = self.cache.refresh("/obj/sim")["states"]
        self.assertEqual(states["rock"]["created"], ["rock"])
        self.assertEqual(states["grav"]["created"], [])
        self.assertEqual(states["grav"]["frame"], 7)
        (rock,) = states["grav"]["objects"]
        self.assertEqual((rock["name"], rock["points"], rock["prims"]), ("rock", 8, 6))
        self.assertLess(rock["center"][1], 0)   # it fell
        self.assertEqual(states["grav"]["data"],
                         [{"data": "Forces/Gravity_grav", "type": "SIM_ForceGravity", "objects": ["rock"]}])
        self.assertIn("Solver", [d["data"] for d in states["solver"]["data"]])
        self.assertIn("Geometry", [d["data"] for d in states["rock"]["data"]])
        json.dumps(states)

    def test_smoke_fields(self):
        dop = hou.node("/obj").createNode("dopnet", "smoke")
        smoke = dop.createNode("smokeobject", "smoke")
        smoke.parm("uniformvoxels").set("max")
        smoke.parm("uniformdiv").set(10)
        smoke.parmTuple("size").set((2, 4, 2))
        smoke.parmTuple("t").set((0, 3, 0))
        ball = hou.node("/obj").createNode("geo").createNode("sphere")
        ball.parmTuple("rad").set((.5, .5, .5))
        ball.parmTuple("t").set((0, 4, 0))
        density = ball.parent().createNode("isooffset")
        density.setInput(0, ball)
        density.parm("output").set("fogvolume")
        smoke.parm("density_soppath").set(density.path())
        smoke.setDisplayFlag(True)
        hou.setFrame(1)
        dop.simulation().objects()
        (state,) = self.cache.refresh("/obj/smoke")["states"]["smoke"]["objects"]
        self.assertEqual(state["fields"]["density"]["res"], [5, 10, 5])
        self.assertGreater(state["fields"]["density"]["stats"]["max"][0], 0)
        self.assertNotIn("fuel", state["fields"], "0 everywhere")
        for got, want in zip(state["center"], (0, 4, 0)):
            self.assertAlmostEqual(got, want, 1)

    def step(self, first, last):
        """Play in a session with a UI: the playbar callback samples each frame."""
        from tebiki import experiment
        for f in range(first, last + 1):
            self.play(f, f)
            experiment.SimTracker.of(self.grav).sample()

    def start(self, **spec):
        from tebiki import experiment
        spec = dict({"kind": "parm", "node": "grav", "parm": "forcey", "from": -9.80665, "to": -2}, **spec)
        self.grav.parm("forcey").set(spec["from"]) if not self.dop.simulation().memoryUsage() else None
        exp = experiment.Experiment("/obj/sim", spec, cache=self.cache)
        exp.start()
        return exp

    def assert_refused(self, words):
        from tebiki import experiment
        with self.assertRaises(experiment.ExperimentError) as e:
            self.start()
        self.assertIn(words, str(e.exception))

    def test_experiment_compares_the_same_frame(self):
        self.grav.parm("forcey").set(-9.80665)
        self.assert_refused("play the timeline")
        self.step(1, 1)
        self.assert_refused("play the timeline")
        self.step(2, 6)
        exp = self.start()
        self.assertTrue(self.dop.node("file_output").isDisplayFlagSet())  # flags stay
        self.assertEqual(exp.state()["frame"], 6)
        self.assertEqual(exp.state()["observed"], exp.state()["from"])
        cooks = self.grav.cookCount()
        self.grav.parm("forcey").set(-2)
        self.assertTrue(exp.state()["reached"])
        self.assertIsNone(exp.state()["after"])
        self.assertEqual(self.grav.cookCount(), cooks)     # Tebiki did not simulate
        self.step(4, 8)
        self.step(6, 6)
        self.assertIsNone(exp.state()["after"], "a replay from the middle shows the old result")
        self.step(1, 5)
        self.assertIsNone(exp.state()["after"])
        self.step(6, 6)
        state = exp.state()
        y = [state[k]["objects"][0]["center"][1] for k in ("before", "after")]
        self.assertAlmostEqual(y[1] / y[0], 2 / 9.80665, places=2)
        self.step(7, 8)
        self.assertEqual(exp.state()["after"], state["after"])   # later frames do not replace it
        cooks = self.grav.cookCount()
        exp.restore()
        self.assertAlmostEqual(self.grav.parm("forcey").eval(), -9.80665, places=5)
        self.assertEqual(self.grav.cookCount(), cooks)
        self.assert_refused("out of date")
        self.step(1, 4)
        exp = self.start()
        self.assertEqual(exp.state()["frame"], 4)
        exp.restore()

    def test_start_works_from_any_frame(self):
        """With "frame", Start never refuses: it waits until the simulation gets there."""
        self.grav.parm("forcey").set(-9.80665)
        self.step(1, 1)                                   # at the start frame, as after a reset
        exp = self.start(frame=5)
        self.assertIsNone(exp.state()["before"])
        self.step(2, 7)                                   # plays past the frame
        state = exp.state()
        self.assertEqual((state["frame"], state["after"]), (5, None))
        self.assertIsNotNone(state["before"])
        self.grav.parm("forcey").set(-2)
        self.step(1, 7)
        self.assertGreater(exp.state()["after"]["objects"][0]["center"][1],
                           exp.state()["before"]["objects"][0]["center"][1])
        exp.restore()
        exp = self.start(frame=5)                         # out of date after Restore
        self.step(5, 5)
        self.assertIsNone(exp.state()["before"], "the old result is not a valid 'before'")
        self.step(1, 5)
        self.assertEqual(exp.state()["before"], state["before"])
        exp.restore()

    def test_start_sets_from_and_waits_for_it(self):
        self.grav.parm("forcey").set(-5)
        self.step(1, 5)
        exp = self.start(frame=5)
        self.assertEqual(exp.state()["observed"], exp.state()["from"])
        self.grav.parm("forcey").set(-2)                  # too early: "before" is not recorded yet
        self.step(1, 5)
        self.assertIsNone(exp.state()["before"])
        self.grav.parm("forcey").set(-9.80665)
        self.step(1, 5)
        self.assertIsNotNone(exp.state()["before"])
        exp.restore()
        self.assertEqual(self.grav.parm("forcey").eval(), -5)

    def test_experiment_after_reset_simulation(self):
        self.grav.parm("forcey").set(-9.80665)
        self.step(1, 5)
        exp = self.start()
        self.grav.parm("forcey").set(-2)
        self.dop.parm("resimulate").pressButton()
        self.assertIsNone(exp.state()["after"])
        self.step(5, 5)      # the viewport simulates from the start to the current frame
        state = exp.state()
        self.assertGreater(state["after"]["objects"][0]["center"][1], state["before"]["objects"][0]["center"][1])
        self.grav.parm("forcey").set(-1)
        self.assertIsNone(exp.state()["after"])    # another edit: the result is old again
        exp.restore()

    def test_edit_at_a_late_start_frame(self):
        self.dop.parm("startframe").set(5)
        self.grav.parm("forcey").set(-9.80665)
        self.step(4, 5)
        self.assert_refused("play the timeline")
        self.step(6, 6)
        exp = self.start()
        self.assertEqual(exp.state()["frame"], 6)
        self.step(5, 5)
        self.grav.parm("forcey").set(-2)    # edited while at the start frame
        self.step(5, 6)
        self.assertIsNotNone(exp.state()["after"])
        exp.restore()

    def test_scene_check_solves_only_the_start_frame(self):
        from tebiki import scene
        self.dop.parm("startframe").set(3)
        hou.setFrame(10)
        self.assertEqual(scene._check_dops(self.dop), [])
        self.assertEqual((hou.frame(), self.dop.simulation().time()), (10, 0))
        self.rock.parm("soppath").set("/obj/nowhere")
        self.dop.parm("resimulate").pressButton()
        (warning,) = scene._check_dops(self.dop)
        self.assertIn("'rock' has cook errors", warning)
        self.dop.createNode("file")
        self.assertIn("not checked", scene._check_dops(self.dop)[0])

    def test_cache_follows_the_simulation(self):
        self.play(1, 2)
        first = self.cache.refresh("/obj/sim")
        self.assertIs(self.cache.refresh("/obj/sim"), first)
        self.play(3, 4)
        self.assertEqual(self.cache.refresh("/obj/sim")["states"]["grav"]["frame"], 4)
        self.dop.parm("resimulate").pressButton()
        self.assertTrue(self.cache.is_stale("/obj/sim"))


if __name__ == "__main__":
    unittest.main()
