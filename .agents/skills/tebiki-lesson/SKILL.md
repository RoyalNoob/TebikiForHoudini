---
name: tebiki-lesson
description: Write, edit, convert or check a Tebiki lesson (a lesson.json that walks a learner through a Houdini node network). Use when the user wants a new lesson for a network, scene or HDA, wants to add or change steps, groups, questions or experiments in a lesson, wants to turn an existing network breakdown or write-up into a lesson, or asks why a lesson fails its check. Not for changing Tebiki's own code or view.
---

# Tebiki lesson authoring

You help a teacher write a Tebiki lesson. Everything you do here must also be possible by hand: the teacher owns the lesson, and the network's behavior never changes.

## The format: read it, do not remember it

Read these before you write a lesson, every time. Do not rely on a copy of the schema in your head or in this file: the format grows.

- `README.md`, section "Writing a lesson": folder layout, where lessons live, the field table, and the check commands.
- `python/tebiki/lesson.py`, `validate()`: the exact rules. If it disagrees with the README, `validate()` is right.
- `lessons/door_with_polka_dots/lesson.json`: a full example.

## Commands

Run them from the repo root with `python` on `PYTHONPATH`:
- PowerShell: `$env:PYTHONPATH = "$PWD\python"`
- Bash / macOS / Linux: `PYTHONPATH="$PWD/python"` (in Git Bash on Windows: `PYTHONPATH="$(cygpath -w "$PWD/python")"`)

```
python -m tebiki.lesson check <lesson.json>            # offline: schema, source file, links, step nodes in group
hython -m tebiki.lesson check --scene <lesson.json>    # loads the scene: missing nodes/parms, cook errors, experiment from, boxes
python -m tebiki.lesson add-ids <lesson.json>          # ids for steps that have none, then runs check
```

`hython` is in `$HFS/bin` (for example `C:/Program Files/Side Effects Software/Houdini 22.0.xxx/bin/hython.exe`). Errors (exit code 1) break the lesson for the learner: fix them. Read every warning and fix it or tell the teacher why it stays.

## Workflow

1. **Find the network.** Open the scene or install the HDA the teacher names. Work on the real network. Build a sample network only when the teacher asks, and never move existing nodes.
2. **Scaffold.** Create `<lessons folder>/<slug>/lesson.json`, starting from `tebiki.lesson.new_lesson(network)`. The lessons folder is one of those the README lists (ask which, if unclear). Set `source`, `title`, `topic`, `intro`. Each network box becomes a group with `"source": "networkbox", "status": "accepted"`. Where there are no boxes, propose groups with `"source": "llm", "status": "draft"`. A group you put together yourself (a box plus nodes outside it, or a doc section with no box) gets `"source": "manual", "status": "draft"`. `check --scene` compares only `networkbox` groups with their box; to keep that check, put a node outside a box in its own small `manual` group instead.
3. **Draft steps**, one group at a time, in the order the data flows. Then run `add-ids`. Never change the id of an existing step: learners' progress is stored per id.
4. **Check.** Run `check`, then `check --scene` (with `hython`, or through a connected Houdini MCP). Fix the errors before you go on.
5. **Preview**, when Houdini is running with a connected Houdini MCP: call `tebiki.host.start_lesson(path)` there and take a screenshot of the view. Walk the tour once.
6. **Hand over.** List what you drafted: groups still `draft`, every step you wrote or changed (steps have no status field), and every `notes` answer that is your own reasoning, not stated in the network or a doc. Ask the teacher to accept or edit each one. Do not set a group to `accepted` yourself.

When you edit an existing lesson, change only the lines you need, keep its line endings, and keep its ids.

## Starting from an existing breakdown doc

Teams often have a write-up of the network. Converting it is faster than starting from the network.

First list what the scene really has: in `hython` (or a connected Houdini MCP), `tebiki.export.export_network(path)` gives the boxes, the nodes outside any box and each node's type. Read the values (and expressions) of the control parms with `node.parm(name).eval()`. Map from that list: the doc gives the *why*, the scene gives the names and values. Steps 2 and 3 then follow this mapping:

| In the breakdown | In the lesson |
|---|---|
| One section per network box | One group per box. Unboxed nodes go in a `manual` group, or join a box group (then its `source` is `manual`, not `networkbox`). |
| "How to walk / debug" checkpoints | The tour order, and each step's `nodes` |
| Pitfalls, "why" call-outs | A `question`, with the answer in `notes` |
| Design rules, invariants (what must always hold) | One step on the node that enforces the rule, with an experiment that tries to break it |
| Control parm table | Step 1 body (only the 3 parms that matter most), plus parm experiments on those parms. Take each `from` from the scene, never from the doc's default column: those go stale first |
| Node listings, Mermaid diagrams | Dropped: the view draws the real graph |
| Known issues, change history | Dropped, or one line in `intro` |
| The doc itself | Named in `intro` as the full reference |

Every fact you take from the doc must be checked against the live network: docs go stale. `check --scene` catches node names, parms and experiment `from` values; check the rest yourself, including every number you quote. When the doc and the scene disagree, the scene is right for the lesson; tell the teacher the doc is out of date.

## Code-heavy networks

One wrangle or kernel can hold most of the network. Teach it in parts, not as one node. `lessons/sop_rbf_cage_deformer_vex` (VEX) and `lessons/cop_game_of_life_opencl` (OpenCL) are examples.

- **Read the code as the view numbers it.** Take it from the `code` entry of the node in `tebiki.export.export_network(path)`. It is the text as written, so a backtick expression that pastes in shared code counts as one line. `lines` always uses the first entry: on a node with several code parms, you cannot point at the others.
- **Split by block**: setup, main loop, output. One step per block, each with the node first in `nodes` and `"lines": [first, last]` (1-based). Rule of thumb: one step per 10 to 20 lines that do one thing. A short snippet needs only one step; one dense line can be a step of its own. Skip boilerplate. The "one step per 10 nodes" rule does not apply here.
- **Say what the block is for**, then explain only the lines that are hard to read. Quote short expressions in backticks; the view already shows the code.
- **Ask questions the code can answer**, with the answer in `notes`. Locate: "Which line makes `speed` negative for some points?" Predict: "What does point 0 get for `Cd` if `amount` is 0?" Work the answer out from the code, and test it in the scene when you can.
- **Point at the values, do not copy them.** The node panel lists the attributes a SOP adds or removes, the value range of each number attribute, and the range per channel of each COP layer. Write "click the node and read the range of `coeff`". Array attributes have no values there.
- **OpenCL: bindings first.** Before the kernel body, one step explains what goes in and out: the `#bind` lines, or the node's binding parms when the code has none. Say which layer or attribute each name is, and whether the kernel reads it, writes it or both.
- **Check the ranges by eye.** `check --scene` warns only when the node has no code or the range runs past its end. After any change to the code, read each range again.

## Simulations (DOP networks and solver SOPs)

`lessons/dop_simple_rbd` (rigid bodies), `lessons/dop_smoke_trail` (smoke) and `lessons/dop_flip_viscosity` (FLIP) are examples of DOP networks, and `lessons/sop_vellum_weld` of a solver SOP. In a SOP network, a solver SOP (Vellum, Pyro, RBD Bullet, FLIP, MPM, Solver) has the simulation inside, and its experiments need a `frame` too. The points below apply to both; the last one is only for solver SOPs.

- **Choose a short simulation**: the learner plays it again for every experiment. Aim for a few seconds over the frames the lesson needs. When the real one is slow, ask the teacher for a light version (fewer pieces, larger voxels).
- **Say "play first" in `intro`.** Tebiki never simulates, and a saved scene has nothing simulated. Say which frame to play to.
- **Order the steps by role**: objects, merge and relationships, forces, solver. Explain what data a node attaches; the view lists it.
- **Give each experiment a `"frame"`.** An experiment compares one frame. With `frame`, Start always works and tells the learner when to play and how far. Choose a frame where the change shows, and say in `predict` what happens there ("Frame 48 is after the first bounce").
- **Pick parms whose effect the experiment can show**: object count, points, prims, the center and size of each object, attached data, and the range and mean of each field (such as `density`, `temperature`, `vel`). The center of smoke is where most of the density is. When the learner must see one number, name it in `predict`: a fluid lists many.
- **Set a menu parm by name** in `from` and `to` (`"none"`), and say in `predict` which label the menu shows. A toggle is 1 or 0: say which is off. A parm with an expression, such as the particle separation of many FLIP scenes, cannot be used.
- **Run each experiment yourself** before you write its answer: reset, play, and read the values with both parm values. Simulations often surprise.
- **With a solver SOP, opening the view cooks the network at the current frame.** At a late frame that simulates every frame before it, and Houdini waits. Tell the learner in `intro` to open the lesson at the start frame, or after playing. An experiment compares points, prims, attribute values, and the center and size of the bounding box. Set `watch` to the node below the solver that shows the result. The view shows only the first output of a node, so explain the constraints of a Vellum node in the step.

## Style

- Simple English: short sentences, one idea per step.
- `body`: at most 3 short paragraphs, or 1 paragraph and a list with one line per node. Node and attribute names in `` `code` ``.
- Each step highlights 1 to 5 nodes. Roughly one step per 10 nodes (code nodes: see above).
- `question` asks for a **prediction or an explanation**, never for recall. Good: "Why does `uv` need to be computed before the deformation, not after?", "What changes if `orient` is deleted before Copy to Points?". The answer goes in `notes`.
- Copy few exact numbers (ranges, angles, counts) from the network: no check sees them go stale. When a number matters, ask the learner to read it in the view or the parm.
- An experiment changes one parm from its value in the scene (`from`) to `to`. `predict` names what to watch ("Do the dots keep their places?"). The parm must not have an expression or keyframes. When `node` is a control null in another group, set `"watch"` to the output node whose result the learner should observe. On a TOP network, remind the learner to cook after changing the parm. On a DOP network, see "Simulations".
- Link the Houdini help page (`"help": "/nodes/<context>/<type>"`, such as `/nodes/sop/blast`, `/nodes/cop/noise`, `/nodes/lop/copytopoints`, `/nodes/top/wedge`, or `/nodes/dop/rbdsolver`) of each node type the first time it appears. Older node types can have no help page, and `check` does not test help links: open each one.
- Do not count steps or experiments in `intro` ("At three steps you..."): the count goes stale when a step changes.
- Code nodes (VEX wrangles, OpenCL, Python): see "Code-heavy networks". Explain the code that is in the network; do not rewrite it or add code nodes.
- Add network boxes or sticky notes to the network only after the teacher agrees.
