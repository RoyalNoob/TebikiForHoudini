import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from tebiki import lesson as L, progress as P  # noqa: E402


def make_lesson(root, folder="door", step_ids=("a", "b", "c", "d"), version="1.0"):
    les = L.new_lesson("/obj/door1", {"type": "Door", "version": version})
    les["title"], les["topic"] = "Door", "Scattering"
    les["groups"].append({"id": "g", "title": "", "nodes": [], "source": "manual", "status": "draft"})
    les["steps"] = [{"id": i, "group": "g"} for i in step_ids] + [{"group": "g"}]  # last: untracked
    os.makedirs(os.path.join(root, folder), exist_ok=True)
    path = os.path.join(root, folder, "lesson.json")
    L.dump(les, path)
    return path, les


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.store = os.path.join(self.root, "prefs", "tebiki", "progress.json")
        self.path, self.les = make_lesson(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_new_lesson(self):
        s = P.lesson_summary(self.store, self.path, self.les)
        self.assertEqual((s["key"], s["tracked"], s["percent"], s["changed"]), ("door:/obj/door1", 4, 0, False))
        self.assertFalse(os.path.exists(self.store))  # reading writes nothing

    def test_levels_and_summary(self):
        P.set_level(self.store, self.path, self.les, "a", 100)
        P.set_level(self.store, self.path, self.les, "b", 50)
        P.set_level(self.store, self.path, self.les, "c", 75)
        P.set_level(self.store, self.path, self.les, "c", 0)  # 0 clears
        s = P.lesson_summary(self.store, self.path, self.les)
        self.assertEqual(s["percent"], 38)  # (100 + 50 + 0 + 0) / 4, rounded
        self.assertEqual(s["counts"], {0: 2, 25: 0, 50: 1, 75: 0, 100: 1})
        for bad in (30, 101, "50", True):
            with self.assertRaises(ValueError, msg=bad):
                P.set_level(self.store, self.path, self.les, "a", bad)
        with self.assertRaises(ValueError):  # not a step id of the lesson
            P.set_level(self.store, self.path, self.les, "zzz", 50)

    def test_seen_last_step_prediction(self):
        P.mark_seen(self.store, self.path, self.les, "a")
        first = P.lesson_progress(self.store, self.path, self.les)["steps"]["a"]["seen"]
        P.mark_seen(self.store, self.path, self.les, "a")
        P.set_last_step(self.store, self.path, self.les, "b")
        P.save_prediction(self.store, self.path, self.les, "b", "more dots")
        got = P.lesson_progress(self.store, self.path, self.les)
        self.assertEqual(got["steps"]["a"]["seen"], first)  # the first view is kept
        self.assertEqual(got["last_step"], "b")
        self.assertEqual(got["steps"]["b"]["prediction"], "more dots")
        with self.assertRaises(ValueError):
            P.save_prediction(self.store, self.path, self.les, "b", "x" * (P.MAX_PREDICTION + 1))

    def test_changed_lesson_keeps_unknown_steps(self):
        P.set_level(self.store, self.path, self.les, "d", 100)
        path, les = make_lesson(self.root, step_ids=("a", "b"), version="1.1")  # d is gone
        s = P.lesson_summary(self.store, path, les)
        self.assertTrue(s["changed"])
        self.assertEqual((s["tracked"], s["percent"]), (2, 0))
        P.set_level(self.store, path, les, "a", 50)  # a visit: no longer changed
        self.assertFalse(P.lesson_summary(self.store, path, les)["changed"])
        with open(self.store, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["lessons"]["door:/obj/door1"]["steps"]["d"]["level"], 100)

    def test_reset(self):
        other, other_les = make_lesson(self.root, folder="other")
        P.set_level(self.store, self.path, self.les, "a", 100)
        P.set_level(self.store, other, other_les, "a", 100)
        P.reset(self.store, P.lesson_key(self.path, self.les))
        self.assertEqual(P.lesson_summary(self.store, self.path, self.les)["percent"], 0)
        self.assertEqual(P.lesson_summary(self.store, other, other_les)["percent"], 25)
        P.reset(self.store)
        self.assertEqual(P.load(self.store)["lessons"], {})

    def test_all_summaries(self):
        moved, moved_les = make_lesson(self.root, folder="moved")
        P.set_level(self.store, moved, moved_les, "a", 100)  # opened from another folder
        gone, gone_les = make_lesson(self.root, folder="gone")
        P.set_level(self.store, gone, gone_les, "a", 100)
        os.remove(gone)
        got = {s["key"]: s for s in P.all_summaries(self.store, [self.path, self.path])}
        self.assertEqual(set(got), {"door:/obj/door1", "moved:/obj/door1", "gone:/obj/door1"})
        self.assertEqual(got["moved:/obj/door1"]["percent"], 25)
        self.assertTrue(got["gone:/obj/door1"]["missing"])

    def test_status_text(self):
        status = lambda: P.status_text(P.lesson_summary(self.store, self.path, self.les))  # noqa: E731
        self.assertEqual(status(), "new")
        P.mark_seen(self.store, self.path, self.les, "a")
        self.assertEqual(status(), "new")  # seen, but nothing rated
        P.set_level(self.store, self.path, self.les, "a", 100)
        P.set_level(self.store, self.path, self.les, "b", 50)
        self.assertEqual(status(), "38%")
        for i in "bcd":
            P.set_level(self.store, self.path, self.les, i, 100)
        self.assertEqual(status(), "✓")
        path, les = make_lesson(self.root, version="2.0")
        self.assertEqual(P.status_text(P.lesson_summary(self.store, path, les)), "✓ (changed)")
        path, les = make_lesson(self.root, folder="empty", step_ids=())
        self.assertEqual(P.status_text(P.lesson_summary(self.store, path, les)), "")  # nothing tracked

    def test_overview(self):
        times = iter("2026-01-%02dT00:00:00+00:00" % d for d in range(1, 30))
        P._now, real_now = lambda: next(times), P._now
        try:
            other, other_les = make_lesson(self.root, folder="other")
            other_les["topic"] = ""  # -> Other
            L.dump(other_les, other)
            for i in "abcd":  # all rated, so all 6 are review items; c and d visited last
                P.mark_seen(self.store, self.path, self.les, i)
                P.set_level(self.store, self.path, self.les, i, 50)
            P.mark_seen(self.store, self.path, self.les, "a")  # a: visited again, now the newest
            P.set_level(self.store, other, other_les, "b", 25)
            P.set_level(self.store, other, other_les, "c", 75)
            P.set_last_step(self.store, self.path, self.les, "c")
        finally:
            P._now = real_now
        o = P.overview(self.store, [self.path, other, os.path.join(self.root, "nope", "lesson.json")])
        self.assertEqual([t["topic"] for t in o["topics"]], ["Scattering", "Other"])
        self.assertEqual([t["percent"] for t in o["topics"]], [50, 25])
        self.assertEqual((o["percent"], o["started"], o["total"]), (38, 2, 2))
        rows = {r["key"]: r for r in o["lessons"]}
        self.assertEqual(rows["door:/obj/door1"]["last_index"], 3)
        self.assertEqual(rows["door:/obj/door1"]["status"], "50%")
        # Oldest visit first: "a" was visited again, so it moves behind b, c, d; the other
        # lesson's steps were never seen, so their rating time counts, and it is later still.
        self.assertEqual([(x["lesson"] == other, x["step"]) for x in o["review"]],
                         [(False, "b"), (False, "c"), (False, "d"), (False, "a"), (True, "b")])
        self.assertEqual(o["review"][0]["index"], 2)

    def test_broken_file_is_kept_aside(self):
        os.makedirs(os.path.dirname(self.store))
        with open(self.store, "w") as f:
            f.write("{")
        P.set_level(self.store, self.path, self.les, "a", 25)
        self.assertTrue(os.path.exists(self.store + ".broken"))
        self.assertEqual(P.lesson_summary(self.store, self.path, self.les)["percent"], 6)
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.store)) if n.endswith(".tmp")], [])


if __name__ == "__main__":
    unittest.main()
