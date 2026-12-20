"""Build the release zip: tebiki-<version>.zip.

    python tools/build_release.py [--tag v0.1.0] [--out dist]

The zip extracts straight into a Houdini packages folder:

    tebiki.json      packaging/tebiki.json, a pointer to tebiki/
    tebiki/          the package: tebiki.json, python, toolbar, view, lessons, README, LICENSE

Only files tracked by git go in (no caches, no local files). With --tag, the
tag must be "v" + the version in python/tebiki/__init__.py, or the build stops.
Pure Python, no Houdini needed.
"""

import argparse
import os
import re
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGE_PARTS = ("tebiki.json", "python/", "toolbar/", "view/", "lessons/", "README.md", "LICENSE")


def version():
    with open(os.path.join(ROOT, "python", "tebiki", "__init__.py"), encoding="utf-8") as f:
        match = re.search(r'^__version__\s*=\s*"([^"]+)"', f.read(), re.M)
    if not match:
        raise SystemExit("no __version__ in python/tebiki/__init__.py")
    return match.group(1)


def tracked_files():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True).stdout
    return [p for p in out.decode("utf-8").split("\0") if p]


def package_files(files):
    return sorted(p for p in files if any(p == part or (part.endswith("/") and p.startswith(part))
                                          for part in PACKAGE_PARTS))


def build(out_dir, tag=None):
    ver = version()
    if tag is not None and tag != "v" + ver:
        raise SystemExit("tag %r does not match __version__ %r (expected tag v%s)" % (tag, ver, ver))
    files = package_files(tracked_files())
    if "tebiki.json" not in files or not any(p.startswith("python/tebiki/") for p in files):
        raise SystemExit("package files missing; run from a git checkout")
    os.makedirs(out_dir, exist_ok=True)
    zip_path = os.path.join(out_dir, "tebiki-%s.zip" % ver)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(os.path.join(ROOT, "packaging", "tebiki.json"), "tebiki.json")
        for p in files:
            z.write(os.path.join(ROOT, p), "tebiki/" + p)
    return zip_path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tag", help="the git tag being released, e.g. v0.1.0; must match __version__")
    parser.add_argument("--out", default=os.path.join(ROOT, "dist"))
    args = parser.parse_args(argv)
    print(build(args.out, args.tag))


if __name__ == "__main__":
    sys.exit(main())
