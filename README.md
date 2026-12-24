# Tebiki for Houdini

**Tebiki** (手引き, "a guiding hand") turns a Houdini node network into a guided lesson. It opens next to your scene in a Help Browser pane, shows the network as groups you can open one at a time, and walks the learner through it step by step: what each part does, which attributes each node adds or removes, questions to think about, and small experiments where the learner changes a parameter in Houdini and sees what happens.

It is made for onboarding: a senior artist writes the lesson once, and new team members learn the setup in their own Houdini, on the real network.

![The Tebiki view: the network on the left, a tour step on the right](docs/images/tebiki-view.jpg)

## Features

- **Network view** of a SOP, Copernicus (COP), Solaris (LOP), TOP or DOP network, with network boxes (or the lesson's own groups) collapsed into labelled blocks. SOP nodes show point and prim counts and +/− badges for the attributes each node adds or removes; COP nodes show their image type and resolution, and a Δ badge where either changes from the node's input; LOP nodes show the prim count and the prims each node adds (+), removes (−) or modifies (Δ); TOP nodes show their work items (states, attribute values, inputs, output files) and the attributes each node adds or removes. Tebiki never cooks a TOP network: cook it in Houdini first. DOP nodes show the objects each node creates (+), the data it attaches to objects (Δ), and the objects that pass through it, with the center, size and field ranges (such as smoke density) of each, at the last simulated frame. Tebiki never runs a simulation: play it in Houdini first. Nodes with code (wrangles, OpenCL, Python) show it in the node panel with line numbers. The node panel also shows attribute values: min, max and mean per component for numbers, the count of unique values for strings, the value of detail attributes, and the range per channel of each COP layer.
- **Guided tour**: steps with text, highlighted nodes, links to the official Houdini docs and to nodes, and questions with a hidden answer.
- **Experiments**: "change this parm from 2 to 0 and predict what happens". Tebiki watches the parm, shows the point and prim counts before and after, and puts the original value back when you click Restore.
- **Lessons are JSON files** that you keep in git next to the scene or the asset.
- Light and dark theme; works with the keyboard.

## Requirements

- Houdini **22.0** or later, on Windows. Other platforms are untested.
- Tested with Houdini Apprentice 22.0.508.

## Install

Tebiki is a [Houdini package](https://www.sidefx.com/docs/houdini/ref/plugins.html). No file needs editing.

### From a release (recommended)

1. Download `tebiki-<version>.zip` from the [Releases](../../releases) page.
2. Extract it into your packages folder, `%USERPROFILE%/Documents/houdini22.0/packages/`, so that you get:
   ```
   packages/
     tebiki.json      a pointer that loads tebiki/tebiki.json
     tebiki/          the package
   ```
3. Start Houdini. The **Tebiki** shelf has **Start Lesson** and **Tebiki View**. If you do not see the shelf, click **+** on the shelf bar and pick **Tebiki**.

To update, delete the `tebiki/` folder and extract the new zip.

### From a git clone

Clone the repository anywhere, then put a one-line pointer file in `packages/` (any name ending in `.json`):

```json
{"package_path": "C:/path/to/TebikiForHoudini"}
```

Or set `HOUDINI_PACKAGE_DIR` to the clone before you start Houdini. Update with `git pull`.

### For a studio

Extract the release once to a shared folder. Then either put the pointer file in `$HSITE/houdini22.0/packages/`, or set `HOUDINI_PACKAGE_DIR` to that folder for everyone.

Houdini reads package files when it starts: restart Houdini after you install or change one.

## Use

- **Start Lesson**: pick a lesson from the list. Tebiki opens or builds its scene and shows the lesson.
- **Tebiki View**: select a node, then click it to open the view of that node's network. Without a lesson you get the network view alone.
- **Tebiki Progress**: your progress in all lessons, grouped by topic, with the steps you marked to review later. Resume or review a lesson from there.
- **Reset Progress**: clears your ratings and predictions in all lessons, after asking. To reset one lesson, use **Reset progress** on the lesson's home page in the view.

In the view, click a group to open it, click a node to see its attributes, and click **Start the tour** to go step by step (the ← and → keys move between steps). **Group** (or the G key) frames the open group again after you pan away; **Fit** (F) shows the whole network. Drag the bar between the network and the panel to resize the panel. At each step, rate how well you got it; Tebiki saves your progress per user in `$HOUDINI_USER_PREF_DIR/tebiki/progress.json`.

## Writing a lesson

A lesson is a folder with a `lesson.json`. If you use an AI coding agent that supports Agent Skills, this repository includes a lesson-authoring skill at `.agents/skills/tebiki-lesson/SKILL.md`.

### Where lessons live

Start Lesson lists the lesson folders in `$TEBIKI/lessons/` and in every `tebiki/lessons/` folder on `HOUDINI_PATH`. The package ships with example lessons in `$TEBIKI/lessons/`. Keep your own lessons outside the package, so an update never overwrites them:

| For | Put lessons in |
|---|---|
| Yourself | `%USERPROFILE%/Documents/houdini22.0/tebiki/lessons/` |
| A project | `<project>/tebiki/lessons/`, with the project folder on `HOUDINI_PATH` (for example through `$JOB` in your project setup) |
| A studio | A studio package (its own git repository) whose folder has `tebiki/lessons/`, added with a package file like Tebiki's |

When two folders have a lesson with the same title, both are listed.

```
lessons/door_with_polka_dots/
  lesson.json      the lesson
  scene.hip        optional: the scene, when it is not an installed asset
```

A short example ([lessons/door_with_polka_dots/lesson.json](lessons/door_with_polka_dots/lesson.json) is a full one):

```json
{
  "schema": 1,
  "network": "/obj/geo1",
  "source": {"hip": "scene.hip"},
  "title": "Polka dots that stay put",
  "topic": "Scattering",
  "intro": "The tour follows the data from the door to the dots.",
  "groups": [
    {"id": "make-door", "title": "1. Make the basic door", "source": "manual", "status": "accepted",
     "nodes": ["door", "with_normals", "project_texture_space", "select_door"]}
  ],
  "steps": [
    {"id": "texture-space", "group": "make-door", "title": "Texture space: the key idea",
     "nodes": ["project_texture_space"],
     "body": "`project_texture_space` adds a **uv** attribute.",
     "links": [{"label": "UV Project", "help": "/nodes/sop/uvproject"}],
     "question": "Which class is the uv attribute on?",
     "notes": "It is a **point** attribute.",
     "experiment": {"kind": "parm", "node": "select_door", "parm": "input", "from": 2, "to": 0,
                    "predict": "Do the dots keep their places?"}}
  ]
}
```

| Field | Meaning |
|---|---|
| `network` | The network the lesson is about, as an absolute node path. |
| `source` | Where the scene comes from. `{"hip": "scene.hip"}` opens a scene (it asks first when the open scene has unsaved changes). `{"otl": "<path>", "type": "<node type>", "unlock": true}` installs an asset and creates the node at `network`. When the network is inside the asset (an Object asset with a COP network in it, for example), add `"node": "/obj/<name>"`: the asset node is created there, and `network` is a path inside it. Paths can use variables and are relative to the lesson folder. |
| `hda` | Optional: `{"type", "version"}` of the asset the lesson was written for. Tebiki warns when the scene has another version. |
| `title`, `intro`, `topic` | Optional text. `topic` groups the lesson on the Tebiki Progress page (lessons without one are under "Other"). |
| `groups` | Parts of the network: `id`, `title`, `nodes` (node names), `source` (`manual`, `networkbox` or `llm`) and `status` (`accepted` or `draft`). |
| `steps` | The tour, in order. Each step belongs to a `group`. The other fields are optional: `id`, `title`, `body` (Markdown: paragraphs, `- ` lists, `**bold**`, `` `code` ``), `nodes` to highlight, `links`, a `question` with its answer in `notes`, `lines`, and one `experiment`. |
| step `id` | A unique name such as `texture-space`. Progress is saved per step id, so a step without one is not tracked, and changing an id loses the learner's progress on that step. Reordering steps is safe. `add-ids` (below) fills in the missing ones. |
| step `lines` | `[first, last]`, 1-based: lines of the code of the step's first node (a wrangle snippet, an OpenCL kernel, Python code) to show highlighted in the step. The step needs `nodes`. `check --scene` warns when the node has no code or fewer lines. A node with several code parms (such as the TOP Python Processor) uses the first one that is not empty. |
| `links` | Each has a `label` and one of `help` (a Houdini docs path such as `/nodes/sop/scatter`), `node` (a node name), `step` (a step index: `0` is the first step) or `url`. |
| `experiment` | `{"kind": "parm", "node", "parm", "from", "to", "predict"}`: the learner changes the parm from `from` to `to` in Houdini. Tebiki displays the node and compares it before and after: points, prims, bounding box and the values that changed for a SOP, image type and resolution for a COP, prim count and changed prims for a LOP, work items for a TOP, objects, their centers and sizes, and field ranges for a DOP. For a menu parm, `from` and `to` can be the menu names. On a TOP network, the learner cooks after changing the parm; the experiment updates when the cook ends. On a DOP network, give the `frame` to compare at (a whole number): after Start, Tebiki asks the learner to play to it, then to change the parm, reset the simulation and play to it again. Without `frame`, the learner must play to a frame before Start works. A solver SOP (Vellum, Pyro, RBD Bullet, FLIP, MPM, Solver) at or above the displayed node works the same way, unless `node` is below the solver. Optional `watch`: another node to display and count instead, such as the output node when `node` is a control null. |

### Checking a lesson

```
python -m tebiki.lesson check <lesson.json>            # no Houdini needed
hython -m tebiki.lesson check --scene <lesson.json>    # also loads the scene and checks against it
python -m tebiki.lesson add-ids <lesson.json>          # gives each step without an id one, from its title
```

Run them with Tebiki's `python` folder on `PYTHONPATH`. `check` reports errors (the lesson breaks for the learner, exit code 1) and warnings. Without Houdini it checks the schema, that the source file exists, the step links, and that each step's nodes are in its group. With `--scene` it also reports missing nodes and parms, cook errors, experiment `from` values that differ from the scene, and groups that no longer match their network box. For a DOP network it solves the start frame to find node errors, unless the network has a File node, which could write to disk. `add-ids` changes only the lines it adds ids to.

When a lesson starts, Tebiki writes the lesson's path into the user data `tebiki_lesson` of the network node, so **Tebiki View** finds the lesson again in the saved `.hip`. Without that user data, Tebiki View looks for `$HIP/tebiki/<path>.json`, where the network path has `/` written as `+` (`/obj/geo1` → `obj+geo1.json`).

## Known limitations

- **Port 8100.** Tebiki serves the view from Houdini's web server at `http://127.0.0.1:8100/walk/`. Houdini runs one web server per session. If another tool already started it, or the port is taken, Tebiki shows a static view instead: the network and the tour work, but experiments are off, and the status bar says so.
- **Help links** open the docs page in a new tab of the Tebiki Help Browser. Houdini has no Python call for this, so Tebiki uses an internal part of the Houdini 22 Help Browser. If a later Houdini changes it, the page opens in a new Help Browser window instead.
- Made and tested for SOP, Copernicus (COP), Solaris (LOP), TOP and DOP networks.
- Values: per class, attributes on more than 2 million elements are not read. Array and dictionary attributes are left out.
- TOP: a saved scene has no work items, so a TOP lesson starts with a cook. Up to 1000 work items per node are read; the panel lists the first 50.
- DOP: a saved scene is not simulated, so a DOP lesson starts with playing the timeline. The view shows the last simulated frame; open it again to see another one. Object data is read for the first 50 objects. Relationships are not shown. Fields that are 0 everywhere are left out, and fields over 5 million voxels show only their resolution. Volumes in SOP networks show no values.
- DOP experiments: a parm changed outside an experiment, without a new run, is not noticed, so "before" can be out of date. Reset the simulation after Start to be sure. The same is true for solver SOPs.
- Solver SOPs: opening the view cooks the network at the current frame, and that simulates every frame before it. Open it at the start frame, or after playing. A solver that is not wired above the displayed node (for example, read with a DOP Import) is not recognized.
- LOP: a stage is read up to 5000 prims. A node that edits exactly the prims its input just edited shows no Δ.

## Development

- Tests: `python -m unittest tests.test_lesson tests.test_progress` (no Houdini needed) and `hython tests/hou_test_core.py`.

### Releasing

Set `__version__` in `python/tebiki/__init__.py`, commit, then push a tag `v<version>` (for example `v0.1.0`). The GitHub Action `.github/workflows/release.yml` runs the lesson tests, builds `tebiki-<version>.zip` with `tools/build_release.py`, and attaches it to a GitHub Release. The build stops when the tag and `__version__` differ. To build the zip locally, run `python tools/build_release.py`.

## License

[MIT](LICENSE)
