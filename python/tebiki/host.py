"""Host the teaching view in a Houdini Help Browser pane.

Two modes:

* ``server``: Tebiki routes on Houdini's web server (hwebserver), under
  ``/walk/``. The view fetches ``/walk/data.json``. Live features (v1) need it.
* ``file``: the view is written as one HTML file with the data inlined, and
  the pane opens it from disk. Used when the server cannot take Tebiki routes.

hwebserver facts (Houdini 22.0.508, see plan section 8): one server per
process, and routes registered after ``run()`` are not served. So Tebiki can
own the server only when it registers its routes and starts it first. When
another tool (for example fxhoudinimcp) already runs the server, Tebiki falls
back to ``file`` mode.

Cook rule: the handlers never cook. ``open_view`` refreshes the cache and
builds the export on the main thread; the handlers return what it stored.
"""

import json
import os
import re
import threading
import time

import hou

from tebiki import export, lesson as lesson_mod, progress, scene, view

DEFAULT_PORT = 8100
ROUTE = "/walk/"

_lock = threading.Lock()
# data: network path -> view data dict; lesson_paths: network path -> its lesson.json
_state = {"server": None, "data": {}, "lesson_paths": {}}


def _view_html():
    return _read(view.VIEW_HTML)


def _register_routes():
    import hwebserver

    @hwebserver.urlHandler(ROUTE, is_prefix=True)
    def tebiki_route(request):
        path = request.path()
        if not path.startswith(ROUTE):
            return hwebserver.notFoundResponse(request)
        rest = path[len(ROUTE):]
        if rest in ("", "index.html"):
            return hwebserver.Response(_view_html(), content_type="text/html; charset=utf-8")
        if rest == "data.json":
            network = request.GET().get("network", "")
            with _lock:
                data = _state["data"].get(network)
            if data is None:
                return hwebserver.Response(json.dumps({"error": "no data for %r; open the view from Houdini" % network}),
                                           status=404, content_type="application/json")
            return hwebserver.Response(json.dumps(data), content_type="application/json")
        if rest == "experiment":
            return _experiment_route(request)
        if rest == "help" and request.method() == "POST":
            return _help_route(request)
        if rest == "progress":
            return _progress_route(request)
        if rest == "overview":
            return hwebserver.Response(_read(OVERVIEW_HTML), content_type="text/html; charset=utf-8")
        if rest == "overview.json":
            return _main_thread_route(request, lambda body: overview_data(), get=True)
        if rest == "open" and request.method() == "POST":
            return _main_thread_route(request, lambda body: open_from_overview(body.get("lesson", ""), body.get("step")))
        if rest == "mark" and request.method() == "POST":
            return _mark_route(request)
        return hwebserver.notFoundResponse(request)


OVERVIEW_HTML = os.path.join(os.path.dirname(view.VIEW_HTML), "overview.html")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _main_thread_route(request, action, get=False):
    """Run ``action(body)`` on the main thread (it uses hou) and answer with its result as JSON."""
    body = {}
    if not get:
        try:
            body = json.loads(request.body() or "{}")
        except ValueError:
            return _json({"error": "body must be JSON"}, 400)
    import hdefereval
    try:
        return _json(hdefereval.executeInMainThreadWithResult(action, body))
    except Exception as e:
        return _json({"error": str(e)}, 400)


def _overview_lesson_paths():
    """The lessons the overview lists: those in lesson_folders(), plus (in progress.overview)
    the ones in progress.json that were opened from other folders."""
    return [path for _, path in lesson_mod.find_lessons(lesson_folders())]


def overview_data():
    """The data of the "My progress" page. Main thread (lesson_folders uses hou)."""
    return progress.overview(progress_file(), _overview_lesson_paths())


def open_from_overview(lesson_path, step=None):
    """Start a lesson listed on the overview, at ``step`` (an id). Main thread.

    Only lessons the overview lists can be opened: the request comes over HTTP, and a
    lesson can load a .hip or install an asset, so a path from anywhere is refused.
    """
    known = {os.path.normcase(r["path"]) for r in overview_data()["lessons"]
             if not r.get("missing") and r.get("path")}
    if os.path.normcase(os.path.abspath(lesson_path)) not in known:
        raise ValueError("not a lesson on the overview: %r" % lesson_path)
    network = start_lesson(lesson_path, step=step)
    return {"ok": network is not None}


def open_progress():
    """Shelf tool entry point: show the "My progress" page in a Help Browser pane."""
    base = start_server()
    if not base:
        hou.ui.displayMessage("Tebiki: My progress needs Tebiki's web server, which is not available "
                              "(another tool uses Houdini's web server, or port %d is taken)." % DEFAULT_PORT)
        return None
    _show_in_pane(base + "overview")
    return base + "overview"


def progress_file():
    """$HOUDINI_USER_PREF_DIR/tebiki/progress.json: one file per user, for all lessons."""
    return os.path.join(hou.text.expandString("$HOUDINI_USER_PREF_DIR"), "tebiki", "progress.json")


_PROGRESS_ACTIONS = {
    "seen": lambda f, p, les, b: progress.mark_seen(f, p, les, b.get("step")),
    "level": lambda f, p, les, b: progress.set_level(f, p, les, b.get("step"), b.get("level")),
    "last_step": lambda f, p, les, b: progress.set_last_step(f, p, les, b.get("step")),
    "prediction": lambda f, p, les, b: progress.save_prediction(f, p, les, b.get("step"), b.get("text")),
    "reset": lambda f, p, les, b: progress.reset(f, progress.lesson_key(p, les)),
}


def _progress_route(request):
    """GET ?network=: the lesson's progress. POST {network, action, step, level|text}: change it.

    Plain file work (no hou), so it runs on the server thread.
    """
    if request.method() == "GET":
        network = request.GET().get("network", "")
    else:
        try:
            body = json.loads(request.body() or "{}")
        except ValueError:
            return _json({"error": "body must be JSON"}, 400)
        network = body.get("network", "")
    with _lock:
        data = _state["data"].get(network)
        lesson_path = _state["lesson_paths"].get(network)
        store = _state.get("progress_file")
    if not data or not data.get("lesson") or not lesson_path or not store:
        return _json({"error": "no lesson file for %r" % network}, 404)
    les = data["lesson"]
    try:
        if request.method() != "GET":
            action = _PROGRESS_ACTIONS.get(body.get("action"))
            if action is None:
                raise ValueError("unknown action %r" % body.get("action"))
            action(store, lesson_path, les, body)
        return _json(progress.lesson_progress(store, lesson_path, les))
    except (OSError, ValueError) as e:
        return _json({"error": str(e)}, 400)


def _json(obj, status=200):
    import hwebserver
    return hwebserver.Response(json.dumps(obj), status=status, content_type="application/json")


def _experiment_route(request):
    """GET: state (never cooks). POST {action: start|restore, network, step}: runs on the main thread."""
    if request.method() == "GET":
        with _lock:
            exp = _state.get("experiment")
        return _json({"active": exp is not None, "state": exp.state() if exp else None})
    try:
        body = json.loads(request.body() or "{}")
    except ValueError:
        return _json({"error": "body must be JSON"}, 400)
    import hdefereval
    try:
        result = hdefereval.executeInMainThreadWithResult(_experiment_action, body)
    except Exception as e:
        return _json({"error": str(e)}, 400)
    return _json(result)


_HELP_PATH = re.compile(r"^/[A-Za-z0-9_./-]+$")


def _help_route(request):
    """POST {help: "/nodes/sop/scatter"}: open that docs page in a new tab of the lesson's Help Browser."""
    try:
        path = json.loads(request.body() or "{}").get("help", "")
    except ValueError:
        return _json({"error": "body must be JSON"}, 400)
    if not _HELP_PATH.match(path) or ".." in path:
        return _json({"error": "not a help path: %r" % path}, 400)
    import hdefereval
    try:
        how = hdefereval.executeInMainThreadWithResult(open_help, path)
    except Exception as e:
        return _json({"error": str(e)}, 400)
    return _json({"ok": True, "opened": how})


def _mark_route(request):
    """POST {network, groups, focus, nodes} (layout B): mark them on the network editor.
    {clear: true} removes the marks."""
    try:
        body = json.loads(request.body() or "{}")
    except ValueError:
        return _json({"error": "body must be JSON"}, 400)
    import hdefereval
    from tebiki import overlay
    try:
        if body.get("clear"):
            hdefereval.executeInMainThreadWithResult(overlay.uninstall)
            return _json({"ok": True})
        result = hdefereval.executeInMainThreadWithResult(
            _mark_and_watch, body.get("network", ""), body.get("groups") or [], body.get("focus"),
            body.get("nodes") or [], bool(body.get("frame", True)), bool(body.get("select", True)),
            bool(body.get("frame_group")))
    except Exception as e:
        return _json({"error": str(e)}, 400)
    return _json(dict(result, ok=True))


def _mark_and_watch(*args):
    from tebiki import overlay
    result = overlay.mark(*args)
    _watch_pane()
    return result


# ---- Watchdog: what happens when the lesson pane goes away -----------------
# Houdini keeps the pane objects of closed or hidden panes (after a .hip load),
# so a lesson pane counts only when it still has a Qt window.
_watch = {"on": False, "last_seen": 0.0, "next": 0.0}
GONE_AFTER = 2.0   # seconds with no lesson pane; also covers a new pane whose window is not made yet


def _lesson_tabs():
    tabs = []
    for tab in hou.ui.paneTabs():
        if tab.type() != hou.paneTabType.HelpBrowser:
            continue
        try:
            window = tab.qtParentWindow()
            if window is not None and ROUTE in tab.url():
                tabs.append((tab, window))
        except (hou.Error, RuntimeError):
            pass
    return tabs


def _shown(tab, window):
    try:
        return tab.isCurrentTab() and window.isVisible() and not window.window().isMinimized()
    except (hou.Error, RuntimeError):
        return False


def _running_experiment():
    with _lock:
        exp = _state.get("experiment")
    return exp if exp and exp.state()["status"] == "running" else None


def _watch_pane():
    """Watch the lesson pane while marks or an experiment need it. Main thread only."""
    if _watch["on"] or not hou.isUIAvailable():
        return
    _watch.update(on=True, last_seen=time.time(), next=0.0)
    hou.ui.addEventLoopCallback(_watchdog)


def _stop_watch():
    _watch["on"] = False
    try:
        hou.ui.removeEventLoopCallback(_watchdog)
    except hou.OperationFailed:
        pass


def _watchdog():
    """Hidden pane: hide the marks. Closed pane: clear the marks and restore the experiment."""
    from tebiki import overlay
    now = time.time()
    if now < _watch["next"]:
        return
    _watch["next"] = now + 0.5
    try:
        exp = _running_experiment()
        if not overlay.active() and exp is None:
            return _stop_watch()
        tabs = _lesson_tabs()
        if tabs:
            _watch["last_seen"] = now
            overlay.set_hidden(not any(_shown(t, w) for t, w in tabs))
            return
        if now - _watch["last_seen"] < GONE_AFTER:
            return
        overlay.uninstall()
        if exp is not None:
            exp.restore()
            hou.ui.setStatusMessage("Tebiki: the lesson pane closed; the experiment's parm is restored.")
        _stop_watch()
    except Exception as e:   # never leave a failing callback in the event loop
        print("Tebiki: pane watchdog stopped (%s)" % e)
        _stop_watch()


HELP_BASE = "https://www.sidefx.com/docs/houdini"


def _web_views(widget):
    from PySide6 import QtWidgets
    return [v for v in widget.findChildren(QtWidgets.QWidget) if v.metaObject().className() == "QWebEngineView"]


def open_help(help_path):
    """Open the official docs page ``help_path`` without replacing the lesson. Main thread only.

    First choice: a new tab in the Help Browser that shows the lesson (what a
    middle click does). That uses Houdini 22 internals, so when they are not
    there, open the page in a new floating Help Browser with HOM instead.
    Return "tab" or "window".
    """
    try:
        _open_help_tab(help_path)
        return "tab"
    except Exception as e:
        print("Tebiki: no Help Browser tab (%s); opening a new Help Browser window." % e)
    pane = hou.ui.curDesktop().createFloatingPaneTab(hou.paneTabType.HelpBrowser, size=(900, 700))
    pane.displayHelpPath(help_path)
    return "window"


def _open_help_tab(help_path):
    """A new tab in the lesson's Help Browser, through its Qt widget.

    HOM has no call for Help Browser tabs, so this uses BR_QtTabbedWebBrowser
    (Houdini 22): its "new tab" slot, then the URL of the new tab's web view.
    """
    from PySide6 import QtCore, QtWidgets
    url = HELP_BASE + help_path + ".html"
    browsers = [w for w in QtWidgets.QApplication.allWidgets()
                if w.metaObject().className() == "BR_QtTabbedWebBrowser" and w.isVisible()
                and any(ROUTE in v.url().toString() for v in _web_views(w))]
    if not browsers:
        raise RuntimeError("no Help Browser shows the lesson")
    browser = browsers[0]
    before = set(map(id, _web_views(browser)))
    QtCore.QMetaObject.invokeMethod(browser, "handleNewTabAction")
    new = [v for v in _web_views(browser) if id(v) not in before]
    if not new or not hasattr(new[0], "setUrl"):
        raise RuntimeError("the Help Browser did not open a tab")
    new[0].setUrl(QtCore.QUrl(url))
    return url


def _experiment_action(body):
    from tebiki import experiment
    action = body.get("action")
    with _lock:
        current = _state.get("experiment")
    if action == "restore":
        if current:
            current.restore()
        return {"active": False, "state": current.state() if current else None}
    if action == "start":
        if current and current.state()["status"] == "running":
            current.restore()
        network = body.get("network", "")
        with _lock:
            data = _state["data"].get(network)
        if data is None or not data.get("lesson"):
            raise ValueError("no lesson for %r" % network)
        steps = data["lesson"].get("steps", [])
        index = int(body.get("step", -1))
        if not 0 <= index < len(steps) or not steps[index].get("experiment"):
            raise ValueError("step %r has no experiment" % index)
        exp = experiment.Experiment(network, steps[index]["experiment"])
        exp.start()
        _watch_pane()
        with _lock:
            _state["experiment"] = exp
        return {"active": True, "state": exp.state()}
    raise ValueError("unknown action %r" % action)


def start_server(port=DEFAULT_PORT):
    """Register Tebiki routes and start hwebserver in the background.

    Return the base URL, or None when the server cannot serve Tebiki routes
    (it already runs, or the port is taken).
    """
    with _lock:
        if _state["server"]:
            return _state["server"]
    try:
        import hwebserver
        _register_routes()
        hwebserver.run(port=port, in_background=True)
    except Exception as e:  # port taken, or hwebserver missing
        print("Tebiki: web server not available (%s); using file mode." % e)
        return None
    base = "http://127.0.0.1:%d%s" % (port, ROUTE)
    if not _server_answers(base):
        print("Tebiki: another tool owns the web server; using file mode.")
        return None
    with _lock:
        _state["server"] = base
    return base


def _server_answers(base):
    """True when our route answers. A second run() is a silent no-op, so check."""
    import urllib.request
    try:
        with urllib.request.urlopen(base + "index.html", timeout=2) as r:
            return r.status == 200 and b"Tebiki" in r.read(4096)
    except Exception:
        return False


def current_network():
    """The network to show: the parent of the selected node, else the network editor's network."""
    selected = hou.selectedNodes()
    if selected:
        return selected[0].parent()
    if hou.isUIAvailable():
        for pane in hou.ui.paneTabs():
            if pane.type() == hou.paneTabType.NetworkEditor and pane.isCurrentTab():
                return pane.pwd()
    return None


def file_name_for(network):
    """A file name for ``network``: its path with "/" written as "+" (/obj/geo1 -> obj+geo1).

    Node names cannot contain "+", so the name maps back to one path only;
    "_" would not, because node names can contain "_". The root is "+".
    """
    return network.path().strip("/").replace("/", "+") or "+"


def lesson_path_for(network):
    """Where the JSON export of the lesson lives: $HIP/tebiki/<obj+geo1>.json."""
    return os.path.join(hou.text.expandString("$HIP"), "tebiki", file_name_for(network) + ".json")


LESSON_USER_DATA = "tebiki_lesson"   # on the network node: path to its lesson.json


def _portable(path):
    """Write ``path`` with $TEBIKI or $HIP in front when it is under one, so the .hip
    still finds the lesson on another machine."""
    path = os.path.normpath(path)
    for var in ("TEBIKI", "HIP"):
        root = hou.text.expandString("$" + var)
        if root and root != "$" + var:
            root = os.path.normpath(root)
            if os.path.normcase(path).startswith(os.path.normcase(root) + os.sep):
                return "$%s/%s" % (var, os.path.relpath(path, root).replace(os.sep, "/"))
    return path.replace(os.sep, "/")


def lesson_file_of(network):
    """The lesson.json for ``network``: the one its user data points to, else
    $HIP/tebiki/<obj+geo1>.json. None when neither exists."""
    pointer = network.userData(LESSON_USER_DATA)
    if pointer:
        path = hou.text.expandString(pointer)
        if os.path.isfile(path):
            return path
    path = lesson_path_for(network)
    return path if os.path.exists(path) else None


def lesson_folders():
    """Where Start Lesson looks: $TEBIKI/lessons, then each tebiki/lessons on HOUDINI_PATH."""
    folders = [os.path.join(hou.text.expandString("$TEBIKI"), "lessons")]
    try:
        folders += list(hou.findDirectories("tebiki/lessons"))
    except hou.OperationFailed:
        pass
    return folders


def start_lesson(path, step=None):
    """Build or open the scene of the lesson at ``path`` and show its view.

    A "hip" source replaces the scene (asks first when it has unsaved changes).
    An "otl" source installs the asset and creates its node at source.node
    (default: the lesson's network path), if missing; it does not clear the scene.
    Return the network node, or None when the user cancelled.
    """
    les = lesson_mod.load(path)
    src = les.get("source") or {}
    if "hip" in src:
        hip = lesson_mod.source_path(path, src["hip"], hou.text.expandString)
        if hou.hipFile.hasUnsavedChanges() and hou.ui.displayMessage(
                "Tebiki: open the lesson scene %s?\nUnsaved changes in this scene will be lost." % hip,
                buttons=("Open", "Cancel"), default_choice=1, close_choice=1) != 0:
            return None
    network = scene.load_source(path, les)
    if hasattr(network, "setDisplayFlag"):
        network.setDisplayFlag(True)
    network.setUserData(LESSON_USER_DATA, _portable(path))
    open_view(network, lesson=les, step=step)
    return network


def choose_lesson():
    """Shelf tool entry point: pick a lesson from a list and start it."""
    lessons = lesson_mod.find_lessons(lesson_folders())
    titles = [_with_status(title, path) for title, path in lessons] + [BROWSE_ENTRY]
    message = "Start a lesson:" if lessons else (
        "No lessons found in\n" + "\n".join(lesson_folders()) + "\n\nBrowse for a lesson.json:")
    picked = hou.ui.selectFromList(titles, exclusive=True, title="Tebiki",
                                   message=message, column_header="Lesson")
    if not picked:
        return None
    if picked[0] < len(lessons):
        return start_lesson(lessons[picked[0]][1])
    path = browse_lesson()
    return start_lesson(path) if path else None


def _with_status(title, path):
    """``title — 62%`` from the learner's progress. A progress problem never blocks the picker."""
    try:
        status = progress.status_text(progress.lesson_summary(progress_file(), path, lesson_mod.load(path)))
    except (OSError, ValueError, KeyError):  # broken lesson (already marked in its title) or progress file
        return title
    return "%s — %s" % (title, status) if status else title


def reset_all_progress():
    """Shelf tool entry point: forget the learner's progress in every lesson, after asking."""
    path = progress_file()
    if hou.ui.displayMessage("Tebiki: reset all progress?\n\nThis clears every rating and prediction in all lessons "
                             "(%s). It cannot be undone." % path,
                             buttons=("Reset", "Cancel"), default_choice=1, close_choice=1,
                             severity=hou.severityType.Warning) != 0:
        return False
    progress.reset(path)
    hou.ui.setStatusMessage("Tebiki: all progress was reset.")
    return True


BROWSE_ENTRY = "Browse for a lesson file..."


def browse_lesson():
    """Ask for a lesson.json anywhere on disk; return its path, or None when cancelled."""
    picked = hou.ui.selectFile(title="Tebiki: open a lesson", pattern="*.json",
                               chooser_mode=hou.fileChooserMode.Read)
    if not picked:
        return None
    path = os.path.normpath(hou.text.expandString(picked))
    if os.path.isdir(path):
        path = os.path.join(path, lesson_mod.LESSON_FILE)
    if not os.path.isfile(path):
        hou.ui.displayMessage("Tebiki: no lesson file at\n" + path)
        return None
    return os.path.normpath(path)


def prepare(network, lesson=None):
    """Cook (main thread), export and store the view data. Return it."""
    data_export = export.export_network(network.path(), with_attributes=True)
    path = lesson_file_of(network)  # start_lesson sets the pointer before it gets here
    if lesson is None and path:
        lesson = lesson_mod.load(path)
    data = view.view_data(data_export, lesson)
    with _lock:
        _state["data"][network.path()] = data
        _state["lesson_paths"][network.path()] = path if lesson else None
        _state["progress_file"] = progress_file()  # hou: main thread only, so look it up here
    return data


def view_url(network, mode="auto", port=DEFAULT_PORT, lesson=None, step=None):
    """Prepare the data and return the URL to open (server or file)."""
    data = prepare(network, lesson)
    base = start_server(port) if mode in ("auto", "server") else None
    if base:
        from urllib.parse import quote
        return base + "?network=" + quote(network.path()) + ("&step=" + quote(step) if step else "")
    out_dir = os.path.join(hou.text.expandString("$HOUDINI_TEMP_DIR"), "tebiki")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, file_name_for(network) + ".html")
    view.build(data["export"], out, data["lesson"])
    return "file:///" + out.replace("\\", "/").lstrip("/")


def _show_in_pane(url):
    """Show ``url`` in a new floating Help Browser pane named tebiki.

    Old tebiki panes are closed, not reused: after a .hip load Houdini hides
    their windows but keeps the pane objects, so a URL sent to one is never
    seen. The pane is made after the current event (deferred), so a
    start_lesson that just loaded a scene does not lose it.
    """
    def show():
        for tab in hou.ui.paneTabs():
            if tab.type() == hou.paneTabType.HelpBrowser and tab.name().startswith("tebiki"):
                try:
                    tab.close()
                except (hou.OperationFailed, hou.ObjectWasDeleted):
                    pass
        pane = hou.ui.curDesktop().createFloatingPaneTab(hou.paneTabType.HelpBrowser, size=(900, 700))
        pane.setName("tebiki")
        pane.setUrl(url)

    try:
        import hdefereval
        hdefereval.executeDeferred(show)
    except ImportError:
        show()


def open_view(network=None, mode="auto", lesson=None, step=None):
    """Shelf tool entry point: show the view of ``network`` in a Help Browser pane."""
    network = network or current_network()
    if network is None:
        hou.ui.displayMessage("Tebiki: select a node, or open a network in the network editor.")
        return None
    url = view_url(network, mode, lesson=lesson, step=step)
    if url.startswith("file:") and mode == "auto":
        hou.ui.setStatusMessage("Tebiki: the web server is not available (another tool uses it, or port %d is taken). "
                                "The view is static: experiments are off." % DEFAULT_PORT,
                                severity=hou.severityType.Warning)
    _show_in_pane(url)
    return url
