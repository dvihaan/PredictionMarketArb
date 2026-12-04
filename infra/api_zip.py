#!/usr/bin/env python3
"""Zip the API functions' code for infra/deploy.sh.

    python3 infra/api_zip.py infra/api <zip to write>

The zip holds the *.py files of the folder, at its root, sorted by name, each with a fixed modification time and mode
(2020-01-01 00:00, 0644) and deflate at a fixed level, so the zip's bytes depend only on the files' names and contents.
deploy.sh names the upload after the zip's hash, and the functions' version changes with the name: a checkout that only
touches the files' times must not update the functions. Exits 1, writing nothing, if the folder has no .py files.
Standard library only.
"""
import glob
import os
import sys
import zipfile

FIXED_TIME = (2020, 1, 1, 0, 0, 0)
MODE = 0o100644                         # a regular file, rw-r--r--


def build(folder, out):
    names = sorted(os.path.basename(p) for p in glob.glob(os.path.join(folder, "*.py")) if os.path.isfile(p))
    if not names:
        raise SystemExit(f"no .py files in {folder}")
    tmp = out + ".part"
    try:
        with zipfile.ZipFile(tmp, "w") as z:
            for name in names:
                info = zipfile.ZipInfo(name, FIXED_TIME)
                info.create_system = 3              # Unix, whatever machine builds it
                info.external_attr = MODE << 16
                with open(os.path.join(folder, name), "rb") as f:
                    z.writestr(info, f.read(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    build(sys.argv[1], sys.argv[2])
