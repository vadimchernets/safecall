#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Safecall: does every file the answer names actually exist?

The failure this catches is specific and common, and a person of sixty has no defence against it:
an AI writes "there is a contract-2024.pdf in your folder, and it says…" and there is no such
file. The sentence is fluent, the filename is plausible, and the person believes it — sometimes
about a document they then go looking for at the bank.

V1 meets the same problem in its folder council and answers it the same way: every path a seat
cites is checked against the disk, and a citation that does not resolve is not an answer
(`docs/ARCHITECTURE.md:183-185`, `docs/AGENT-MODE-CLI.md:1-7`).

This does the checking half. It reads text on standard input, pulls out everything that looks like
a file name or a path, and says which of them are really on the disk.

  python3 paths.py --folder <folder> < answer.txt

It deliberately does NOT judge the sentence around the name - it says what is there and what is
not, and the skill decides what to do about it.
"""

import argparse
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _console import safe_streams  # noqa: E402

# Extensions a person of this product actually deals with, plus the ones an AI invents about them.
EXT = (r"txt|md|pdf|docx?|xlsx?|pptx?|rtf|odt|ods|csv|tsv|json|ya?ml|xml|html?|zip|rar|7z|"
       r"jpe?g|png|heic|gif|webp|mp3|m4a|wav|mov|mp4|py|js|mjs|ts|tsx|sh|log|env|ini|cfg|conf")

# A path, or a bare file name. Quotes and « » are how both AIs and people fence a filename.
# Shapes, tried in this order at each place in the text:
#   1. a fenced name that may hold spaces:  "my folder/a b.txt"
#   2. a Windows path with its drive letter or a UNC share:  C:\quiz\real.txt  \\server\share\x.txt
#      (the colon is a stop character everywhere else, so the drive letter needs its own shape)
#   3. an explicit path from the root or home:  /x/y.txt  ~/x.txt  ./x.txt  ../x.txt
#   4. a relative path with folders:  class/worksheet.txt  class\worksheet.txt  (either slash)
#   5. a bare name.ext
_STOP = r"\s«»\"'`,;:!?()\[\]{}"
CANDIDATE = re.compile(
    r"""[«"'`]\s*([^«»"'`\n]{1,200}?\.(?:%(ext)s))\s*[»"'`]    # fenced, may hold spaces
        |
        (?:[«"'`]\s*)?                      # optional opening fence
        (
          (?<![\w])[A-Za-z]:[\\/][^%(stop)s]+     # drive letter:  C:\quiz\real.txt  C:/quiz/real.txt
          |
          \\\\[^%(stop)s/\\]+[\\/][^%(stop)s]+   # UNC share:  \\server\share\x.txt
          |
          (?:~|\.{1,2})?/[^%(stop)s]+         # something with a slash
          |
          (?:[^%(stop)s/\\]+[/\\])*          # folders (either slash) before the name
          [^%(stop)s/\\]+\.(?:%(ext)s)\b       # or a bare name.ext
        )
    """ % {"ext": EXT, "stop": _STOP}, re.X | re.I)

# A web address is taken out of the text before the search. ":" stops a name, so without this the
# rest of "https://host/en.zip" was read as the path //host/en.zip and looked up on the disk.
# The first shape is an address in quotes, which may hold spaces. file:// stays: it is a local file.
URL = re.compile(
    r"""(?<=[«"'`])\s*(?:https?|ftp)://[^«»"'`\n]*?\.(?:%(ext)s)(?=\s*[»"'`])
        |
        (?:https?|ftp)://[^\s<>«»"'`。、，）】]*
    """ % {"ext": EXT}, re.X | re.I)

# Things that look like a file and are not one: URLs, versions, domains, money.
NOT_A_FILE = re.compile(
    r"^(?:https?:|mailto:|www\.)|^\d+\.\d+$|^v?\d+(?:\.\d+){1,}$", re.I)


def candidates(text: str):
    seen, out = set(), []
    for m in CANDIDATE.finditer(URL.sub(" ", text)):
        raw = (m.group(1) or m.group(2)).rstrip(".,;:!?»\"'`)")
        if not raw or NOT_A_FILE.search(raw):
            continue
        if raw in seen:
            continue
        seen.add(raw)
        out.append(raw)
    return out


def resolve(name: str, base: Path):
    """Where this name really is, if anywhere. Returns (exists, where)."""
    # A Windows-style path (class\worksheet.txt) is the same path on any system.
    name = name.replace("\\", "/")
    p = Path(os.path.expanduser(name))
    tries = [p] if p.is_absolute() else [base / p, Path.cwd() / p]
    for t in tries:
        try:
            if t.exists():
                return True, str(t)
        except OSError:
            continue
    # Not at the named place - but maybe the same name lives somewhere under the folder. Saying
    # "there is no such file" when it is one folder down is its own kind of wrong answer.
    leaf = Path(name).name
    if leaf and leaf != name:
        try:
            for found in list(base.rglob(leaf))[:1]:
                return False, f"not at the named path, but a file by this name is here: {found}"
        except OSError:
            pass
    else:
        try:
            for found in list(base.rglob(leaf))[:1]:
                if found.parent != base:
                    return True, str(found)
        except OSError:
            pass
    return False, ""


def main(argv=None):
    safe_streams()
    ap = argparse.ArgumentParser(description="Safecall: check named files against the disk.")
    ap.add_argument("--folder", help="the person's folder; defaults to the current one")
    ap.add_argument("--text", help="text given directly as an argument; otherwise read from standard input")
    args = ap.parse_args(argv)

    base = Path(args.folder).expanduser().resolve() if args.folder else Path.cwd().resolve()
    text = args.text if args.text is not None else sys.stdin.read()

    names = candidates(text)
    if not names:
        print("No file was named in this text — nothing to check.")
        return 0

    good, bad = [], []
    for n in names:
        ok, where = resolve(n, base)
        (good if ok else bad).append((n, where))

    for n, where in good:
        print(f"  exists: {n}" + (f"  → {where}" if where and where != n else ""))
    for n, where in bad:
        print(f"  MISSING: {n}" + (f"  ({where})" if where else ""))

    print(f"\nfiles named: {len(names)} · found: {len(good)} · not found: {len(bad)}")
    if bad:
        print("Do NOT tell the person a file that was not found exists. Either fix the name, "
              "or say plainly that no such file is in the folder.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
