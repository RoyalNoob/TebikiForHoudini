"""Lesson file, schema 1.

Pure Python (no ``hou``), so it can be tested outside Houdini.

A lesson is pinned to a network path and, when the network belongs to an HDA,
to the HDA type and version. ``check_pin`` compares a lesson with the current
state that ``tebiki.export`` reports.
"""

import json
import os
import re

SCHEMA_VERSION = 1

GROUP_SOURCES = ("networkbox", "manual", "llm")
GROUP_STATUSES = ("draft", "accepted")
EXPERIMENT_KINDS = ("parm",)  # v0. v1 adds: bypass, display, input.
LINK_KINDS = ("help", "node", "step", "url")  # help: Houdini help path, e.g. "/nodes/sop/scatter"


# Where the scene of a lesson comes from (optional "source" block):
#   {"hip": "scene.hip"}  a scene file, relative to the lesson folder
#   {"otl": "$HFS/.../X.otl", "type": "X", "unlock": true}  an asset; the node is
#       created at the lesson's "network" path
#   {"otl": ..., "type": "X", "node": "/obj/X1", "unlock": true}  the same, with the
#       asset node at "node" and the lesson's network inside it (/obj/X1/copnet1)
SOURCE_KINDS = ("hip", "otl")

LESSON_FILE = "lesson.json"


class LessonError(ValueError):
    """The lesson file does not match schema 1."""


def find_lessons(folders):
    """Return [(title, path to lesson.json)] for each <folder>/<name>/lesson.json, by title.

    A file that does not load is listed with its error as the title, so a teacher sees it.
    """
    found, seen = [], set()
    for folder in folders:
        if not folder or not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            path = os.path.normpath(os.path.join(folder, name, LESSON_FILE))
            if path in seen or not os.path.isfile(path):
                continue
            seen.add(path)
            try:
                found.append((load(path).get("title") or name, path))
            except (OSError, ValueError) as e:
                found.append(("%s (broken: %s)" % (name, e), path))
    return sorted(found, key=lambda item: item[0].lower())


def source_path(lesson_path, path, expand=os.path.expandvars):
    """Resolve a path from a source block: variables expanded, relative to the lesson folder."""
    path = expand(path)
    if not os.path.isabs(path):
        path = os.path.join(os.path.dirname(lesson_path), path)
    return os.path.normpath(path)


def new_lesson(network, hda=None):
    """Return an empty lesson pinned to ``network`` (and ``hda``, if given)."""
    return {
        "schema": SCHEMA_VERSION,
        "network": network,
        "hda": dict(hda) if hda else None,
        "groups": [],
        "steps": [],
    }


def load(path):
    with open(path, encoding="utf-8") as f:
        lesson = json.load(f)
    validate(lesson)
    return lesson


def dump(lesson, path):
    validate(lesson)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(lesson, f, indent=2, ensure_ascii=False)
        f.write("\n")


def validate(lesson):
    """Raise LessonError with every problem found. Return None when valid."""
    problems = []

    def need(cond, msg):
        if not cond:
            problems.append(msg)

    if not isinstance(lesson, dict):
        raise LessonError("lesson must be a JSON object")
    need(lesson.get("schema") == SCHEMA_VERSION,
         "schema must be %d, got %r" % (SCHEMA_VERSION, lesson.get("schema")))
    need(isinstance(lesson.get("network"), str) and lesson.get("network", "").startswith("/"),
         "network must be an absolute node path")

    hda = lesson.get("hda")
    if hda is not None:
        need(isinstance(hda, dict) and isinstance(hda.get("type"), str) and hda.get("type"),
             "hda.type must be a non-empty string")
        need(isinstance(hda, dict) and isinstance(hda.get("version"), str),
             "hda.version must be a string (may be empty)")

    for key in ("title", "intro", "topic"):
        need(isinstance(lesson.get(key, ""), str), "%s must be a string" % key)

    src = lesson.get("source")
    if src is not None:
        kinds = [k for k in SOURCE_KINDS if isinstance(src, dict) and k in src]
        need(len(kinds) == 1, "source needs exactly one of %s" % (SOURCE_KINDS,))
        if kinds == ["hip"] or kinds == ["otl"]:
            need(isinstance(src[kinds[0]], str) and src[kinds[0]], "source.%s must be a path" % kinds[0])
        if kinds == ["otl"]:
            need(isinstance(src.get("type"), str) and src.get("type"), "source.type must be a node type")
            need(isinstance(src.get("unlock", False), bool), "source.unlock must be true or false")
            if "node" in src:
                node, network = src["node"], lesson.get("network")
                need(isinstance(node, str) and node.startswith("/") and node != "/"
                     and isinstance(network, str) and (network == node or network.startswith(node.rstrip("/") + "/")),
                     "source.node must be an absolute node path that is the network or holds it")

    group_ids = set()
    for i, g in enumerate(lesson.get("groups", [])):
        where = "groups[%d]" % i
        gid = g.get("id")
        need(isinstance(gid, str) and gid, where + ".id must be a non-empty string")
        need(gid not in group_ids, where + ".id %r is used twice" % gid)
        group_ids.add(gid)
        need(isinstance(g.get("title"), str), where + ".title must be a string")
        need(isinstance(g.get("nodes"), list) and all(isinstance(n, str) for n in g.get("nodes", [])),
             where + ".nodes must be a list of node names")
        need(g.get("source") in GROUP_SOURCES, where + ".source must be one of %s" % (GROUP_SOURCES,))
        need(g.get("status") in GROUP_STATUSES, where + ".status must be one of %s" % (GROUP_STATUSES,))

    step_ids = set()
    for i, s in enumerate(lesson.get("steps", [])):
        where = "steps[%d]" % i
        if "id" in s:  # optional; a step without an id is not tracked by progress
            sid = s["id"]
            if isinstance(sid, str) and sid:
                need(sid not in step_ids, where + ".id %r is used twice" % sid)
                step_ids.add(sid)
            else:
                problems.append(where + ".id must be a non-empty string")
        need(s.get("group") in group_ids, where + ".group %r is not a group id" % s.get("group"))
        need(isinstance(s.get("question", ""), str), where + ".question must be a string")
        need(isinstance(s.get("notes", ""), str), where + ".notes must be a string")
        # Tour fields (all optional): title, body (small Markdown), nodes to highlight, links.
        need(isinstance(s.get("title", ""), str), where + ".title must be a string")
        need(isinstance(s.get("body", ""), str), where + ".body must be a string")
        need(isinstance(s.get("nodes", []), list) and all(isinstance(n, str) for n in s.get("nodes", [])),
             where + ".nodes must be a list of node names")
        if "lines" in s:  # [first, last], 1-based: lines of the code of the step's first node
            lines = s["lines"]
            need(isinstance(lines, list) and len(lines) == 2 and all(type(n) is int for n in lines)
                 and 1 <= lines[0] <= lines[1],
                 where + ".lines must be [first, last] with 1 <= first <= last")
            need(bool(s.get("nodes")), where + ".lines needs nodes: the lines are in the first node's code")
        for j, link in enumerate(s.get("links", [])):
            kinds = [k for k in LINK_KINDS if k in link]
            need(isinstance(link, dict) and len(kinds) == 1 and isinstance(link.get("label", ""), str),
                 where + ".links[%d] needs a label and exactly one of %s" % (j, LINK_KINDS))
        exp = s.get("experiment")
        if exp is not None:
            need(exp.get("kind") in EXPERIMENT_KINDS,
                 where + ".experiment.kind must be one of %s" % (EXPERIMENT_KINDS,))
            if exp.get("kind") == "parm":
                for key in ("node", "parm"):
                    need(isinstance(exp.get(key), str) and exp.get(key),
                         where + ".experiment.%s must be a non-empty string" % key)
                need("from" in exp and "to" in exp, where + ".experiment needs 'from' and 'to'")
                need(isinstance(exp.get("predict", ""), str), where + ".experiment.predict must be a string")
                need("watch" not in exp or (isinstance(exp["watch"], str) and exp["watch"]),
                     where + ".experiment.watch must be a non-empty string")
                need("frame" not in exp or (type(exp["frame"]) is int),
                     where + ".experiment.frame must be a whole number")

    if problems:
        raise LessonError("; ".join(problems))


def check(lesson, path=None):
    """Authoring checks for a valid lesson, without Houdini. Return (errors, warnings).

    Errors break part of the lesson for the learner; warnings are usually slips.
    ``path`` (the lesson.json) enables the file checks: source file, picker folder.
    """
    errors, warnings = [], []
    groups, steps = lesson.get("groups", []), lesson.get("steps", [])
    members = {g["id"]: set(g["nodes"]) for g in groups}
    used = {s["group"] for s in steps}

    src = lesson.get("source")
    if path and src:
        kind = "hip" if "hip" in src else "otl"
        file = source_path(path, src[kind])
        # A variable set only inside Houdini ($HFS, $JOB...) cannot be checked here.
        if "$" not in file and not os.path.isfile(file):
            errors.append("source.%s: file not found: %s" % (kind, file))
    if path:
        folder = os.path.dirname(os.path.abspath(path))
        if os.path.basename(path) != LESSON_FILE or os.path.basename(os.path.dirname(folder)) != "lessons":
            warnings.append("not at <...>/lessons/<name>/%s: Start Lesson will not list it" % LESSON_FILE)

    for g in groups:
        if not g["nodes"]:
            warnings.append("group %r has no nodes" % g["id"])
        if g["id"] not in used:
            warnings.append("group %r is not used by any step" % g["id"])
        if g["status"] == "draft":
            warnings.append("group %r is a draft: not ready for learners" % g["id"])

    for i, s in enumerate(steps):
        where = "steps[%d] %r" % (i, s.get("title", ""))
        if "id" not in s:
            warnings.append("%s has no id: its progress is not tracked" % where)
        # experiment.node is not checked: a control null in another group is normal.
        outside = [n for n in s.get("nodes", []) if n not in members.get(s["group"], ())]
        if outside:
            warnings.append("%s: nodes not in group %r: %s" % (where, s["group"], ", ".join(outside)))
        for link in s.get("links", []):
            n = link.get("step")
            if "step" in link and not (type(n) is int and 0 <= n < len(steps)):
                errors.append("%s: link %r: step must be a step index 0..%d (0 = first), got %r"
                              % (where, link.get("label", ""), len(steps) - 1, n))
    return errors, warnings


def slug(text):
    return "-".join(re.findall(r"[a-z0-9]+", text.lower()))


def add_ids(text):
    """Give each step without an id a slug of its title. Existing ids never change.

    Works on the lesson file's text and inserts only the ids, so the author's
    layout stays as it is. Return (new text, number of ids added).
    """
    lesson = json.loads(text)
    validate(lesson)
    steps = lesson.get("steps", [])
    taken = {s["id"] for s in steps if "id" in s}
    new = {}
    for i, s in enumerate(steps):
        if "id" in s:
            continue
        base = slug(s.get("title", "")) or "step-%d" % (i + 1)
        sid, n = base, 2
        while sid in taken:
            sid, n = "%s-%d" % (base, n), n + 1
        taken.add(sid)
        new[i] = sid
    if not new:
        return text, 0

    # Find the top-level steps array: the one that decodes to the lesson's steps.
    dec = json.JSONDecoder()
    for m in re.finditer(r'"steps"\s*:\s*\[', text):
        try:
            if dec.raw_decode(text, m.end() - 1)[0] == steps:
                break
        except ValueError:
            pass
    else:
        raise LessonError("cannot find the steps array in the text")
    pos, inserts = m.end(), []
    for i, s in enumerate(steps):
        pos = text.index("{", pos)  # only whitespace and commas lie between steps
        if i in new:
            inserts.append((pos + 1, '"id": %s%s' % (json.dumps(new[i]), ", " if s else "")))
        pos = dec.raw_decode(text, pos)[1]
    for at, ins in reversed(inserts):
        text = text[:at] + ins + text[at:]
    validate(json.loads(text))
    return text, len(new)


def main(argv=None):
    """python -m tebiki.lesson check|add-ids <lesson.json>; hython -m tebiki.lesson check --scene <lesson.json>"""
    import argparse
    parser = argparse.ArgumentParser(prog="python -m tebiki.lesson")
    parser.add_argument("command", choices=("check", "add-ids"))
    parser.add_argument("path")
    parser.add_argument("--scene", action="store_true",
                        help="also load the lesson's scene and check against it (needs hython)")
    args = parser.parse_args(argv)
    if args.command == "add-ids":
        with open(args.path, encoding="utf-8", newline="") as f:  # newline="": keep CRLF/LF as is
            text, added = add_ids(f.read())
        with open(args.path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        print("added %d step ids" % added)
    try:
        lesson = load(args.path)
    except ValueError as e:  # bad JSON or LessonError
        print("error:", e)
        return 1
    errors, warnings = check(lesson, args.path)
    if args.scene:
        try:
            from tebiki import scene  # needs hou
        except ImportError:
            print("error: --scene needs Houdini: run it with hython")
            return 1
        more = scene.check_scene(args.path, lesson)
        errors, warnings = errors + more[0], warnings + more[1]
    for e in errors:
        print("error:", e)
    for w in warnings:
        print("warning:", w)
    return 1 if errors else 0


def check_pin(lesson, network_export):
    """Compare a lesson with a network export. Return a list of warnings.

    An empty list means the lesson matches the network it was written for.
    """
    warnings = []
    if lesson["network"] != network_export.get("network"):
        warnings.append("network path changed: lesson %r, scene %r"
                        % (lesson["network"], network_export.get("network")))
    want, have = lesson.get("hda"), network_export.get("hda")
    if want and not have:
        warnings.append("lesson is pinned to HDA %r, but the network is not that HDA" % want["type"])
    elif want and have:
        if want["type"] != have.get("type"):
            warnings.append("HDA type changed: lesson %r, scene %r" % (want["type"], have.get("type")))
        elif want["version"] != have.get("version"):
            warnings.append("HDA version changed: lesson %r, scene %r (lesson may be stale)"
                            % (want["version"], have.get("version")))
    names = {n["name"] for n in network_export.get("nodes", [])}
    for g in lesson.get("groups", []):
        for n in g["nodes"]:
            if n not in names:
                warnings.append("group %r: node %r is missing" % (g["id"], n))
    for i, s in enumerate(lesson.get("steps", [])):
        exp = s.get("experiment")
        if exp and exp.get("node") not in names:
            warnings.append("steps[%d]: experiment node %r is missing" % (i, exp.get("node")))
        if exp and "watch" in exp and exp["watch"] not in names:
            warnings.append("steps[%d]: experiment watch node %r is missing" % (i, exp["watch"]))
        for n in s.get("nodes", []) + [l["node"] for l in s.get("links", []) if "node" in l]:
            if n not in names:
                warnings.append("steps[%d]: node %r is missing" % (i, n))
    return warnings


if __name__ == "__main__":
    raise SystemExit(main())
