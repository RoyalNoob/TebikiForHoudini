"""Build the static teaching view: view/index.html with the data inlined.

Pure Python (no ``hou``). The data is the dict from ``tebiki.export`` plus an
optional lesson. The result is one HTML file that works from disk, in the
Help Browser, or on a wiki.
"""

import json
import os

import tebiki
from tebiki import lesson as lesson_mod

VIEW_HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "view", "index.html")
_MARKER = "<script>\n/* Data:"


def view_data(network_export, lesson=None):
    warnings = lesson_mod.check_pin(lesson, network_export) if lesson else []
    return {"export": network_export, "lesson": lesson, "warnings": warnings, "tebiki": tebiki.__version__}


def build(network_export, out_path, lesson=None, template=VIEW_HTML):
    with open(template, encoding="utf-8") as f:
        html = f.read()
    if _MARKER not in html:
        raise RuntimeError("view template has no data marker")
    payload = json.dumps(view_data(network_export, lesson), ensure_ascii=False)
    payload = payload.replace("</", "<\\/")  # keep "</script>" out of the inline script
    inline = "<script>window.TEBIKI_DATA = %s;</script>\n" % payload
    html = html.replace(_MARKER, inline + _MARKER, 1)
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(html)
    return out_path
