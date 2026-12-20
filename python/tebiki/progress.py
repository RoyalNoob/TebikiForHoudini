"""A learner's progress through lessons: one JSON file per user.

Pure Python (no ``hou``), so it can be tested outside Houdini. ``host`` gives
the file path ($HOUDINI_USER_PREF_DIR/tebiki/progress.json).

File, schema 1:
    {"schema": 1, "lessons": {"<folder>:<network>": {
        "title", "path", "last_step", "updated", "lesson_hash", "hda_version",
        "steps": {"<step id>": {"seen", "level", "rated", "prediction"}}}}}

Only steps with an id are tracked. Data of step ids that are no longer in the
lesson is kept, so switching between lesson versions loses nothing.
"""

import datetime
import hashlib
import json
import os
import tempfile
import threading

SCHEMA_VERSION = 1
LEVELS = (0, 25, 50, 75, 100)  # 0: not rated
MAX_PREDICTION = 10000

_lock = threading.Lock()  # the web server calls in from several threads


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def lesson_key(lesson_path, lesson):
    """The lesson folder name plus its network path: stable when the folder moves."""
    return "%s:%s" % (os.path.basename(os.path.dirname(os.path.abspath(lesson_path))), lesson["network"])


def lesson_hash(lesson_path):
    with open(lesson_path, "rb") as f:
        return hashlib.sha1(f.read()).hexdigest()


def load(store):
    """Read the progress file. A missing file is empty progress.

    A file that does not parse is renamed to <name>.broken (never overwritten),
    and progress starts empty.
    """
    try:
        with open(store, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("lessons"), dict):
            raise ValueError("not a progress file")
    except FileNotFoundError:
        return {"schema": SCHEMA_VERSION, "lessons": {}}
    except ValueError:
        os.replace(store, store + ".broken")
        return {"schema": SCHEMA_VERSION, "lessons": {}}
    data["schema"] = SCHEMA_VERSION  # schema 1 is the only one so far: nothing to upgrade
    return data


def save(store, data):
    """Write atomically: a temp file in the same folder, then rename."""
    folder = os.path.dirname(store)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".progress-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, store)
    except BaseException:
        os.remove(tmp)
        raise


def _step_ids(lesson):
    return [s["id"] for s in lesson.get("steps", []) if "id" in s]


def _change(store, lesson_path, lesson, step_id, change):
    """Load, apply ``change(entry, step)`` to the lesson's entry, record the visit, save."""
    if step_id is not None and step_id not in _step_ids(lesson):
        raise ValueError("the lesson has no step with id %r" % step_id)
    with _lock:
        data = load(store)
        entry = data["lessons"].setdefault(lesson_key(lesson_path, lesson), {"last_step": None, "steps": {}})
        step = entry["steps"].setdefault(step_id, {}) if step_id is not None else None
        change(entry, step)
        entry.update(title=lesson.get("title", ""), path=os.path.abspath(lesson_path), updated=_now(),
                     lesson_hash=lesson_hash(lesson_path), hda_version=(lesson.get("hda") or {}).get("version"))
        save(store, data)
    return entry


def mark_seen(store, lesson_path, lesson, step_id):
    """Record a view of a step: "seen" keeps the first time, "visited" the last."""
    def change(e, s):
        s["visited"] = _now()
        s.setdefault("seen", s["visited"])
    return _change(store, lesson_path, lesson, step_id, change)


def set_level(store, lesson_path, lesson, step_id, level):
    """Set the understanding level: 0 (not rated), 25, 50, 75 or 100."""
    if level not in LEVELS or isinstance(level, bool):
        raise ValueError("level must be one of %s" % (LEVELS,))
    return _change(store, lesson_path, lesson, step_id, lambda e, s: s.update(level=level, rated=_now()))


def set_last_step(store, lesson_path, lesson, step_id):
    return _change(store, lesson_path, lesson, step_id, lambda e, s: e.update(last_step=step_id))


def save_prediction(store, lesson_path, lesson, step_id, text):
    if not isinstance(text, str) or len(text) > MAX_PREDICTION:
        raise ValueError("prediction must be a string of at most %d characters" % MAX_PREDICTION)
    return _change(store, lesson_path, lesson, step_id, lambda e, s: s.update(prediction=text))


def reset(store, key=None):
    """Forget the progress of one lesson (by lesson_key), or of all lessons when key is None."""
    with _lock:
        data = load(store)
        if key is None:
            data["lessons"].clear()
        else:
            data["lessons"].pop(key, None)
        save(store, data)


def summary(entry, lesson_path, lesson):
    """Progress of one lesson. ``entry`` is its record in the file, or None when never opened.

    percent: the average level over the tracked steps (unrated counts as 0).
    counts: the number of tracked steps per level.
    changed: the lesson file or its HDA version differs from the last visit.
    """
    entry = entry or {}
    ids = _step_ids(lesson)
    levels = [entry.get("steps", {}).get(i, {}).get("level", 0) for i in ids]
    changed = bool(entry) and (entry.get("lesson_hash") != lesson_hash(lesson_path)
                               or entry.get("hda_version") != (lesson.get("hda") or {}).get("version"))
    return {
        "key": lesson_key(lesson_path, lesson),
        "title": lesson.get("title", ""),
        "topic": lesson.get("topic", ""),
        "path": os.path.abspath(lesson_path),
        "tracked": len(ids),
        "percent": round(sum(levels) / len(ids)) if ids else 0,
        "counts": {level: levels.count(level) for level in LEVELS},
        "last_step": entry.get("last_step"),
        "updated": entry.get("updated"),
        "changed": changed,
    }


def status_text(s):
    """A short status for a summary: "62%", "new" (nothing rated), "✓" (all steps at 100),
    plus " (changed)". Empty for a lesson without tracked steps."""
    if not s.get("tracked"):
        return ""
    if s["counts"][100] == s["tracked"]:
        text = "✓"
    elif s["counts"][0] == s["tracked"]:
        text = "new"
    else:
        text = "%d%%" % s["percent"]
    return text + (" (changed)" if s.get("changed") else "")


def lesson_summary(store, lesson_path, lesson):
    with _lock:
        entry = load(store)["lessons"].get(lesson_key(lesson_path, lesson))
    return summary(entry, lesson_path, lesson)


def lesson_progress(store, lesson_path, lesson):
    """What the view needs: the summary plus the stored record of each step, by id."""
    with _lock:
        entry = load(store)["lessons"].get(lesson_key(lesson_path, lesson))
    result = summary(entry, lesson_path, lesson)
    result["steps"] = (entry or {}).get("steps", {})
    return result


def all_summaries(store, lesson_paths=(), load_lesson=None):
    """Summaries of the lessons at ``lesson_paths`` plus every other lesson in the file.

    ``load_lesson(path)`` reads a lesson (tebiki.lesson.load). A stored lesson
    whose file is gone or broken gets {"key", "title", "path", "missing": True}.
    """
    if load_lesson is None:
        from tebiki.lesson import load as load_lesson
    with _lock:
        stored = load(store)["lessons"]
    result, done = [], set()
    paths = [os.path.abspath(p) for p in lesson_paths]
    paths += [e.get("path") for e in stored.values() if e.get("path") and e.get("path") not in paths]
    for path in paths:
        try:
            les = load_lesson(path)
        except (OSError, ValueError):
            continue
        s = summary(stored.get(lesson_key(path, les)), path, les)
        if s["key"] not in done:
            done.add(s["key"])
            result.append(s)
    for key, e in stored.items():
        if key not in done:
            result.append({"key": key, "title": e.get("title", ""), "path": e.get("path"), "missing": True})
    return result


OTHER_TOPIC = "Other"
REVIEW_ITEMS = 5


def overview(store, lesson_paths, load_lesson=None):
    """Everything the "My progress" page shows.

    lessons: the rows of all_summaries, each with "status" and "last_index"
    (1-based step number of last_step, or None). topics: [{topic, percent,
    keys}] by name, "Other" last; keys sorted by title. percent: the average
    of the lesson percentages (an unstarted lesson counts as 0). review: the
    REVIEW_ITEMS steps rated 25-75 that were visited longest ago.
    """
    if load_lesson is None:
        from tebiki.lesson import load as load_lesson
    loaded = {}

    def load_and_keep(path):
        loaded[os.path.abspath(path)] = les = load_lesson(path)
        return les

    rows = all_summaries(store, lesson_paths, load_and_keep)
    with _lock:
        stored = load(store)["lessons"]
    found = [r for r in rows if not r.get("missing")]
    review = []
    for r in found:
        les = loaded[r["path"]]
        records = stored.get(r["key"], {}).get("steps", {})
        ids = [s.get("id") for s in les.get("steps", [])]
        r["status"] = status_text(r)
        r["last_index"] = ids.index(r["last_step"]) + 1 if r["last_step"] in ids else None
        for i, s in enumerate(les.get("steps", [])):
            rec = records.get(s.get("id")) if s.get("id") else None
            if rec and 25 <= rec.get("level", 0) <= 75:
                review.append({"lesson": r["path"], "lesson_title": r["title"], "step": s["id"], "index": i + 1,
                               "title": s.get("title", ""), "level": rec["level"],
                               "visited": rec.get("visited") or rec.get("seen") or rec.get("rated") or ""})
    review.sort(key=lambda x: x["visited"])

    def average(rs):
        return round(sum(r["percent"] for r in rs) / len(rs)) if rs else 0

    by_topic = {}
    for r in found:
        by_topic.setdefault(r["topic"] or OTHER_TOPIC, []).append(r)
    topics = [{"topic": t, "percent": average(rs),
               "keys": [r["key"] for r in sorted(rs, key=lambda r: r["title"].lower())]}
              for t, rs in sorted(by_topic.items(), key=lambda kv: (kv[0] == OTHER_TOPIC, kv[0].lower()))]
    return {"percent": average(found), "started": sum(1 for r in found if r["updated"]), "total": len(found),
            "lessons": rows, "topics": topics, "review": review[:REVIEW_ITEMS]}
