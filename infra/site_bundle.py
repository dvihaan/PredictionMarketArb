#!/usr/bin/env python3
"""Build the folder the research page is published from.

    python3 infra/site_bundle.py OUT_DIR

Writes (paths relative to OUT_DIR, one per line on stdout):
    index.html, login.html            from infra/site/
    js/**, vendor/**                  from infra/site/js/ and infra/site/vendor/, when they exist
    library/<file>.sql                every query of research/queries/, unchanged
    library/<file>                    every file of research/site_data/, when the folder exists
    library/index.json                {"queries": [{"id", "file", "title", "short", "group", "tests",
                                      "engine_note"?}, ...]} in file-name order; engine_note ("athena") comes from
                                      research/site_data/engine_notes.json ({"<id>": "athena"}) for the queries it
                                      names

Existing files in OUT_DIR are overwritten, others left alone: use a fresh folder. Files and folders that start with
"." are not copied. Standard library only (the page's folder is built on the laptop with python3).
"""
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from research import library  # noqa: E402

PAGES = ("index.html", "login.html")
FOLDERS = ("js", "vendor")               # copied whole, when present
PAGE_KEYS = ("short", "group", "tests")


ENGINE_NOTES = ("athena",)               # the notes the page knows (js/engines.js chooseEngine)


def _engine_notes(path, ids):
    """The {id: note} of engine_notes.json ({} without the file); a ValueError for an id that is not a query or a
    note the page does not know (a typo such as "Athena" would silently send the query back to the browser)."""
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as f:
        notes = json.load(f)
    unknown = sorted(set(notes) - set(ids))
    if unknown:
        raise ValueError("engine_notes.json names no such query: %s" % ", ".join(unknown))
    bad = sorted(id for id, note in notes.items() if note not in ENGINE_NOTES)
    if bad:
        raise ValueError("engine_notes.json: the note of %s must be one of %s" % (
            ", ".join("%s (%r)" % (id, notes[id]) for id in bad), ", ".join(repr(n) for n in ENGINE_NOTES)))
    return notes


def _visible(names):
    return sorted(n for n in names if not n.startswith("."))


def build(out_dir, root=ROOT):
    """Write the bundle of the repository at `root` into `out_dir` (created if missing); the sorted list of the
    paths written, relative to `out_dir` and "/"-separated. A ValueError for a query without its page keys or an
    engine note for a query that does not exist."""
    site = os.path.join(root, "infra", "site")
    site_data = os.path.join(root, "research", "site_data")
    queries = library.load_all(os.path.join(root, "research", "queries"))
    for q in queries:
        for key in PAGE_KEYS:
            if key not in q.meta:
                raise ValueError("%s has no '-- %s:' header line" % (os.path.basename(q.path), key))
    notes = _engine_notes(os.path.join(site_data, "engine_notes.json"), [q.id for q in queries])
    written = []

    def copy(source, relative):
        target = os.path.join(out_dir, *relative.split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(source, target)
        written.append(relative)

    for name in PAGES:
        copy(os.path.join(site, name), name)
    for folder in FOLDERS:
        for here, dirs, names in os.walk(os.path.join(site, folder)):
            dirs[:] = _visible(dirs)
            for name in _visible(names):
                copy(os.path.join(here, name), os.path.relpath(os.path.join(here, name), site).replace(os.sep, "/"))
    entries = []
    for q in queries:
        file = os.path.basename(q.path)
        copy(q.path, "library/" + file)
        entry = {"id": q.id, "file": file, "title": q.title, **{key: q.meta[key] for key in PAGE_KEYS}}
        if q.id in notes:
            entry["engine_note"] = notes[q.id]
        entries.append(entry)
    for name in _visible(os.listdir(site_data) if os.path.isdir(site_data) else []):
        if os.path.isfile(os.path.join(site_data, name)):
            copy(os.path.join(site_data, name), "library/" + name)
    with open(os.path.join(out_dir, "library", "index.json"), "w", encoding="utf-8") as f:
        f.write(json.dumps({"queries": entries}, indent=1, ensure_ascii=False))
    written.append("library/index.json")
    return sorted(written)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: python3 infra/site_bundle.py OUT_DIR", file=sys.stderr)
        sys.exit(2)
    print("\n".join(build(sys.argv[1])))
