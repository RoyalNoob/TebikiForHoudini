"""Build a sample network and write the static view for it. Run with hython:

    hython tests/make_sample_view.py OUT.html
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "python"))

import hou  # noqa: E402

from tebiki import export, lesson, view  # noqa: E402


def build_network():
    hou.hipFile.clear(suppress_save_prompt=True)
    geo = hou.node("/obj").createNode("geo", "geo1")

    def make(kind, x, y, *inputs):
        node = geo.createNode(kind)
        for i, src in enumerate(inputs):
            node.setInput(i, src)
        node.setPosition((x, y))
        return node

    grid = make("grid", 0, 0)
    scatter = make("scatter", 0, -1.5, grid)
    scatter.parm("npts").set(200)
    wrangle = make("attribwrangle", 0, -3, scatter)
    wrangle.parm("snippet").set('f@speed = rand(@ptnum); if (f@speed > 0.5) setpointgroup(0, "fast", @ptnum, 1);')
    box = make("box", 3, -3)
    box.parm("scale").set(0.05)
    copy = make("copytopoints", 1.5, -4.5, box, wrangle)
    clean = make("attribdelete", 1.5, -6, copy)
    clean.parm("ptdel").set("speed")
    side = make("null", -1.5, -4.5, wrangle)  # a branch
    merge = make("merge", 0, -7.5, clean, side)
    merge.setDisplayFlag(True)
    merge.setRenderFlag(True)

    for comment, members in (("Make points", (grid, scatter, wrangle)),
                             ("Instance boxes", (box, copy, clean))):
        nb = geo.createNetworkBox()
        nb.setComment(comment)
        for n in members:
            nb.addNode(n)
        nb.fitAroundContents()
    return geo


def sample_lesson(data):
    les = lesson.new_lesson(data["network"])
    for box in data["boxes"]:
        les["groups"].append({"id": box["name"], "title": box["comment"], "nodes": box["nodes"],
                              "source": "networkbox", "status": "accepted"})
    les["steps"].append({"group": data["boxes"][0]["name"],
                         "question": "Which node adds the 'fast' group?",
                         "experiment": {"kind": "parm", "node": "scatter1", "parm": "npts",
                                        "from": 200, "to": 1000, "predict": "What happens to the box count?"}})
    return les


def main(out):
    geo = build_network()
    data = export.export_network(geo.path(), with_attributes=True)
    print(view.build(data, out, sample_lesson(data)))


if __name__ == "__main__":
    main(sys.argv[1])
