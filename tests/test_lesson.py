import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from tebiki import lesson as L  # noqa: E402


def sample():
    les = L.new_lesson("/obj/geo1", {"type": "rl::kit_surface", "version": "1.2"})
    les["groups"].append({"id": "make-points", "title": "Make points",
                          "nodes": ["grid1", "scatter1"], "source": "networkbox",
                          "status": "accepted"})
    les["steps"].append({"group": "make-points", "question": "How many points after scatter1?",
                         "experiment": {"kind": "parm", "node": "scatter1", "parm": "npts",
                                        "from": 60, "to": 500, "predict": "Density?"}})
    return les


def export(version="1.2", names=("grid1", "scatter1")):
    return {"network": "/obj/geo1", "hda": {"type": "rl::kit_surface", "version": version},
            "nodes": [{"name": n} for n in names]}


class LessonTests(unittest.TestCase):
    def test_valid(self):
        L.validate(sample())

    def test_bad_step_group(self):
        les = sample()
        les["steps"][0]["group"] = "nope"
        with self.assertRaises(L.LessonError):
            L.validate(les)

    def test_bad_experiment_kind(self):
        les = sample()
        les["steps"][0]["experiment"]["kind"] = "teleport"
        with self.assertRaises(L.LessonError):
            L.validate(les)

    def test_step_lines(self):
        les = sample()
        les["steps"][0].update(nodes=["scatter1"], lines=[3, 7])
        L.validate(les)
        for bad in ([0, 2], [5, 4], [3], [1.0, 2], "3-7"):
            les["steps"][0]["lines"] = bad
            with self.assertRaises(L.LessonError, msg=bad):
                L.validate(les)
        les["steps"][0].update(lines=[1, 2], nodes=[])
        with self.assertRaisesRegex(L.LessonError, "lines needs nodes"):
            L.validate(les)

    def test_pin_ok(self):
        self.assertEqual(L.check_pin(sample(), export()), [])

    def test_pin_version_change(self):
        w = L.check_pin(sample(), export(version="1.3"))
        self.assertTrue(any("version changed" in x for x in w))

    def test_pin_missing_node(self):
        w = L.check_pin(sample(), export(names=("grid1",)))
        self.assertEqual(len(w), 2)  # group node + experiment node

    def test_tour_fields(self):
        les = sample()
        les["title"], les["intro"] = "Points", "A short tour."
        les["steps"][0].update({"title": "Scatter", "body": "**Bold** and `code`.", "nodes": ["scatter1"],
                                "links": [{"label": "Scatter help", "help": "/nodes/sop/scatter"},
                                          {"label": "the grid", "node": "grid1"}]})
        L.validate(les)
        self.assertEqual(L.check_pin(les, export()), [])
        les["steps"][0]["links"].append({"label": "bad", "help": "/x", "node": "grid1"})
        with self.assertRaises(L.LessonError):
            L.validate(les)

    def test_tour_missing_node(self):
        les = sample()
        les["steps"][0]["nodes"] = ["gone1"]
        self.assertTrue(any("gone1" in w for w in L.check_pin(les, export())))

    def test_step_ids_and_topic(self):
        les = sample()
        les["topic"] = "Scattering"
        les["steps"].append({"id": "b", "group": "make-points"})
        L.validate(les)  # ids are optional
        self.assertEqual(len(L.check(les)[1]), 1)  # the step without an id
        for bad in ("", 3, "b"):  # empty, not a string, used twice
            les["steps"][0]["id"] = bad
            with self.assertRaises(L.LessonError, msg=bad):
                L.validate(les)
        les["steps"][0]["id"] = "a"
        self.assertEqual(L.check(les), ([], []))
        les["topic"] = 1
        with self.assertRaises(L.LessonError):
            L.validate(les)

    def test_check_offline(self):
        import tempfile
        les = sample()
        les["steps"][0]["id"] = "a"
        les["steps"][0]["nodes"] = ["grid1", "elsewhere"]
        les["steps"][0]["links"] = [{"label": "ok", "step": 0}, {"label": "far", "step": 1},
                                    {"label": "text", "step": "a"}, {"label": "bool", "step": True}]
        les["steps"][0]["experiment"]["node"] = "CTRL"  # a control null outside the group: fine
        les["groups"].append({"id": "empty", "title": "", "nodes": [], "source": "llm", "status": "draft"})
        les["source"] = {"hip": "scene.hip"}
        with tempfile.TemporaryDirectory() as root:
            folder = os.path.join(root, "lessons", "x")
            os.makedirs(folder)
            path = os.path.join(folder, "lesson.json")
            errors, warnings = L.check(les, path)
            self.assertEqual(len(errors), 4, errors)  # missing scene.hip + 3 bad step links
            self.assertIn("scene.hip", errors[0])
            self.assertEqual(sorted(w.split(" ")[0] + " " + w.split(" ")[-1] for w in warnings),
                             ["group learners", "group nodes", "group step", "steps[0] elsewhere"], warnings)
            open(os.path.join(folder, "scene.hip"), "w").close()
            self.assertEqual(len(L.check(les, path)[0]), 3)
            other = os.path.join(root, "x.json")
            self.assertTrue(any("Start Lesson" in w for w in L.check(les, other)[1]))
            self.assertFalse(any("Start Lesson" in w for w in L.check(les, path)[1]))
            self.assertEqual(L.check(les), L.check(les, None))  # no path: no file checks
            self.assertFalse(any("scene.hip" in e for e in L.check(les)[0]))

    def test_add_ids(self):
        import json
        text = ('{"schema": 1, "network": "/obj/geo1",\r\n'
                ' "intro": "\\"steps\\": [ in a string",\r\n'
                ' "groups": [{"id": "g", "title": "", "nodes": [], "source": "manual", "status": "draft"}],\r\n'
                ' "steps": [\r\n'
                '  {"group": "g", "title": "Scatter by UV!"},\r\n'
                '  {"id": "scatter-by-uv", "group": "g"},\r\n'
                '  {"group": "g", "title": "Scatter by uv"},\r\n'
                '  {"group": "g", "nodes": ["a"]}\r\n'
                ' ]}\r\n')
        out, added = L.add_ids(text)
        self.assertEqual(added, 3)
        ids = [s["id"] for s in json.loads(out)["steps"]]
        # the existing id wins; new ids avoid it; an untitled step gets its position
        self.assertEqual(ids, ["scatter-by-uv-2", "scatter-by-uv", "scatter-by-uv-3", "step-4"])
        self.assertIn('  {"id": "step-4", "group": "g", "nodes": ["a"]}\r\n', out)  # layout kept
        self.assertEqual(L.add_ids(out), (out, 0))  # nothing left to add, nothing changes

    def test_roundtrip(self):
        import tempfile
        path = os.path.join(tempfile.mkdtemp(), "l.json")
        L.dump(sample(), path)
        self.assertEqual(L.load(path), sample())


class SourceTests(unittest.TestCase):
    def test_sources(self):
        les = sample()
        for good in ({"hip": "scene.hip"}, {"otl": "$HFS/x.otl", "type": "X", "unlock": True}):
            les["source"] = good
            L.validate(les)
        for bad in ({}, {"hip": "a.hip", "otl": "b.otl", "type": "X"}, {"otl": "b.otl"},
                    {"otl": "b.otl", "type": "X", "unlock": "yes"}):
            les["source"] = bad
            with self.assertRaises(L.LessonError, msg=bad):
                L.validate(les)

    def test_source_node(self):
        """source.node: the asset node, which is the lesson's network or holds it."""
        les = sample()
        les["network"] = "/obj/game/copnet1"
        for node in ("/obj/game", "/obj/game/", "/obj/game/copnet1"):
            les["source"] = {"otl": "x.hda", "type": "X", "node": node}
            L.validate(les)
        for node in ("/obj/gam", "obj/game", "/", "/obj/other", 3):
            les["source"] = {"otl": "x.hda", "type": "X", "node": node}
            with self.assertRaises(L.LessonError, msg=node):
                L.validate(les)

    def test_source_path(self):
        les = os.path.join("root", "door", "lesson.json")
        self.assertEqual(L.source_path(les, "scene.hip"), os.path.normpath("root/door/scene.hip"))
        absolute = os.path.abspath("x.otl")
        self.assertEqual(L.source_path(les, absolute), absolute)

    def test_find_lessons(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            for name, title in (("b", "Beta"), ("a", "alpha")):
                os.mkdir(os.path.join(root, name))
                les = sample()
                les["title"] = title
                L.dump(les, os.path.join(root, name, "lesson.json"))
            os.mkdir(os.path.join(root, "broken"))
            with open(os.path.join(root, "broken", "lesson.json"), "w") as f:
                f.write("{")
            os.mkdir(os.path.join(root, "empty"))
            found = L.find_lessons([root, root, os.path.join(root, "missing")])
        self.assertEqual([t for t, _ in found][:2], ["alpha", "Beta"])
        self.assertTrue(found[2][0].startswith("broken (broken:"))
        self.assertEqual(len(found), 3)

    def test_repo_lessons_are_valid(self):
        here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lessons")
        found = L.find_lessons([here])
        self.assertTrue(found)
        for title, path in found:
            self.assertNotIn("(broken:", title, path)
            self.assertEqual(L.check(L.load(path), path), ([], []), path)  # every step has an id


if __name__ == "__main__":
    unittest.main()
