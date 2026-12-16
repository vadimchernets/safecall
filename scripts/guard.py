#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Safecall guard: nothing is written to an existing file before a copy of it exists.

Runs as a PreToolUse hook on Write and Edit. Reads the tool call on stdin as JSON, finds the file
it is about to change, and makes sure a copy of that file exists before the write goes through.

IT MAKES THE COPY ITSELF. The first version blocked instead and told Claude to run the copy command
- the round of criticism on 26.09.2026 killed that design with two scenarios and both were right:

  (1) Poly A1's own coach writes a state file at the end of every evening - its name per
      language is `state_file` in lang/<code>.json - NEXT.md in every language since 0.1.3, the
      same name Poly A1 uses; the older per-language names stay listed in `state_file_legacy`
      so a file an existing user already has is still found. Second evening on, that file
      exists, so the guard stopped
      the one action that ends a person's evening well, and showed them a shell command
      instead of "done".
  (2) blocking once and allowing afterwards meant that a frightened person who said "no copies"
      lost the protection permanently, at exactly the moment they were most afraid.

Making the copy keeps the promise absolutely and costs the person nothing, so there is nothing to
refuse and nothing to nag about.

What it does NOT do, deliberately:
  - it never blocks a NEW file. There is nothing to lose, and stopping the first `hello.txt` of a
    person's life to lecture them about backups is how you lose that person.
  - it never blocks reading. Read, Grep, Glob are untouched.
  - it fails OPEN on any trouble of its own - python missing, timeout, unreadable input. A guard
    must not be the thing that breaks somebody's session.

It blocks in exactly one case: the copy could not be made, so the write cannot be undone.

Exit 0 always. A block is a "deny" decision on stdout (JSON), whose reason is what Claude is told; anything else
on stdout is a plain line for Claude and the write goes on. Not exit 2 (02.10.2026, measured on Claude Code
2.1.288): on exit 2 Claude Code puts the whole two-line hook command (the sh launcher and its PowerShell twin)
in front of the reason; a "deny" arrives as the reason alone, and blocks just the same.
"""

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _console import safe_streams  # noqa: E402

HERE = Path(__file__).resolve().parent
SNAPSHOT = HERE / "snapshot.py"
LANG_DIR = HERE.parent / "lang"

WRITERS = {"Write", "Edit", "MultiEdit", "NotebookEdit", "apply_patch"}

# Codex edits files with `apply_patch`: the hook payload carries the whole patch text
# (tool_input.command), and the files it changes are named on "*** Update File:" /
# "*** Delete File:" / "*** Move to:" lines. A file that is only ADDED needs no copy.
_PATCH_LINE = re.compile(r"^\*\*\* (?:Update File|Delete File): (.+?)\s*$", re.M)


def _lang_files():
    """Every lang/<code>.json, parsed, as (code, data). Unreadable files are skipped."""
    out = []
    if LANG_DIR.is_dir():
        for f in sorted(LANG_DIR.glob("*.json")):
            try:
                out.append((f.stem, json.loads(f.read_text(encoding="utf-8"))))
            except (OSError, ValueError):
                continue
    return out


def state_file_names():
    """The Poly A1 coach's end-of-evening state file name, per language - one entry per
    lang/<code>.json (`state_file`), every language read the same way. NEXT.md in every
    language since 0.1.3. Not used by the guard's own logic (which is file-name-agnostic - see
    the module docstring), only exposed so that nothing outside lang/*.json has to spell these
    names out.
    """
    return {code: data["state_file"] for code, data in _lang_files() if "state_file" in data}


def legacy_state_file_names():
    """Older per-language state-file names (`state_file_legacy` in lang/<code>.json), written
    before 0.1.3. Recognized for reading only - never created again."""
    names = {}
    for code, data in _lang_files():
        legacy = [n for n in data.get("state_file_legacy", []) if n]
        if legacy:
            names[code] = legacy
    return names


def state_file(folder):
    """Where the state file of `folder` is. Reading: NEXT.md if it exists; otherwise the first
    legacy name that exists (an existing user's file is still found); otherwise NEXT.md - the
    name every new file is written under."""
    folder = Path(folder)
    primary = folder / "NEXT.md"
    if primary.exists():
        return primary
    seen = set()
    for names in legacy_state_file_names().values():
        for name in names:
            if name in seen:
                continue
            seen.add(name)
            if (folder / name).exists():
                return folder / name
    return primary


def _patch_targets(payload):
    """Existing files an apply_patch patch changes or deletes, as Paths (cwd-relative made absolute)."""
    ti = payload.get("tool_input") or {}
    text = ti.get("command") or ti.get("input") or ti.get("patch") or ""
    if isinstance(text, list):
        text = "\n".join(str(x) for x in text)
    base = Path(str(payload.get("cwd") or Path.cwd()))
    out = []
    for name in _PATCH_LINE.findall(str(text)):
        p = Path(name).expanduser()
        out.append(p if p.is_absolute() else base / p)
    return out


def _target(payload):
    ti = payload.get("tool_input") or {}
    for k in ("file_path", "notebook_path", "path"):
        if ti.get(k):
            return Path(str(ti[k])).expanduser()
    return None


def _run(args, timeout=15):
    # The child writes UTF-8 and we read it as UTF-8, whatever the console code page is.
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    return subprocess.run([sys.executable, str(SNAPSHOT), *args], env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout)


def main():
    safe_streams()
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return 0

    if payload.get("tool_name") not in WRITERS:
        return 0

    if payload.get("tool_name") == "apply_patch":
        rc = 0
        for t in _patch_targets(payload):
            rc = _guard_one(t, payload) or rc
        return rc

    target = _target(payload)
    if target is None:
        return 0
    return _guard_one(target, payload)


def _guard_one(target, payload):
    try:
        target = target.resolve()
    except OSError:
        return 0

    if not target.exists():
        return 0                                   # a new file: nothing to lose

    folder = str(Path.cwd())

    # THE COPY IS TRIED FIRST, ALWAYS. The pass list is consulted only after it has failed - see
    # the note above `_has_pass`. Until 26.09.2026 this order was reversed, and one failed copy
    # took a file out of protection for good.
    try:
        covered = _run(["covered", str(target), "--folder", folder, "--minutes", "120"])
        if covered.returncode == 0:
            return 0                               # a fresh copy already covers this file

        made = _run(["save", str(target), "--folder", folder])
    except (OSError, subprocess.SubprocessError):
        return 0                                   # our own trouble is never their problem

    if made.returncode == 0 and "Copy made" in made.stdout:
        # Allowed, with a line Claude can pass on in the person's own language.
        print(f"Safecall: copied \"{target.name}\" before editing — "
              f"say \"put it back the way it was\" to undo.")
        return 0

    # The copy did not happen. Only NOW does the pass matter: has this person already been asked
    # about this file in this same conversation and said yes?
    if _has_pass(target, payload):
        return 0

    # The one case worth stopping for: we could not protect this file, so the change is one-way.
    why = (made.stdout or made.stderr or "").strip().splitlines()
    why = why[0] if why else "reason unknown"
    if not _give_pass(target, payload):
        # We cannot even remember that we asked. Blocking now would block this file FOREVER, with
        # no way through - the person repeats the edit and is refused again, every time. That is
        # the guard breaking the session, which this file forbids at the top. So: let it through
        # and say so. Our own broken home is never their problem.
        print(f"Safecall: could not copy \"{target.name}\" and could not remember asking about "
              f"it - the copies folder is probably unavailable. The edit went through WITH NO "
              f"COPY. Tell the person in THEIR language.")
        return 0
    reason = (f"Safecall: could not copy \"{target.name}\", so this edit would be one-way.\n"
              f"Reason: {why}\n"
              f"Tell the person in THEIR language and ask whether to change the file with no copy. "
              f"If they say yes, repeat the edit - it will go through the second time.")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}, ensure_ascii=False))
    return 0


# ── The pass: how long "yes, change it without a copy" lasts ────────────────────────────────
#
# Until 26.09.2026 this was a file called `uncopyable.txt`, it was consulted BEFORE the copy was
# tried, and nothing ever removed a line from it. One failed copy - a full disk, a file held open
# by Word, a path too long - put that file outside the plugin's promise for good, silently, and
# the person was never told. The council of AIs was asked on 26.09.2026 (Claude Opus, Codex, the
# Google seat; Kimi was out of quota, Grok did not finish) and all three said: fix it.
#
# TWO THINGS CHANGED, AND THE FIRST ONE IS WHAT ACTUALLY FIXES IT:
#
#   1. THE ORDER. The copy is now tried every single time, before the pass is even looked at
#      (`main`). That alone makes a random failure heal itself: next time the disk has room, the
#      copy succeeds and the file is protected again, with no pass involved. No code has to guess
#      WHY the copy failed - the retry answers that for free, which is why there is no
#      "kind of failure" field anywhere here.
#
#   2. THE LIFETIME. A pass now belongs to the conversation the person answered in, and to that
#      file. A secret (`SECRET_NAME` in snapshot.py) can never be copied, so it keeps failing and
#      keeps using its pass - which is the intended behaviour, and it still ends with the
#      conversation. A new conversation asks again, because the person who answered may not even
#      be the one sitting there now.
#
# Claude Code hands a PreToolUse hook the `session_id` of the conversation. If it is ever absent,
# the day is used instead: still an end, just a blunter one. Never "forever" again.

PASSES = "passes.json"
PASS_HOURS = 24


def _pass_key(target: Path, payload) -> str:
    who = str(payload.get("session_id") or "")
    if not who:
        who = "day-" + datetime.now().strftime("%Y-%m-%d")
    return f"{who}\n{target}"


def _pass_root() -> Path:
    return Path(os.environ.get("SAFECALL_HOME", Path.home() / ".safecall"))


def _read_passes():
    """Live passes only. Stale ones are dropped on the way in, so the file cannot grow forever."""
    try:
        raw = json.loads((_pass_root() / PASSES).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    edge = time.time() - PASS_HOURS * 3600
    return {k: v for k, v in raw.items() if isinstance(v, (int, float)) and v > edge}


def _has_pass(target: Path, payload) -> bool:
    return _pass_key(target, payload) in _read_passes()


def _give_pass(target: Path, payload) -> bool:
    """Remember that we asked. False = we could not, and the caller must NOT block."""
    try:
        root = _pass_root()
        root.mkdir(parents=True, exist_ok=True)
        live = _read_passes()
        live[_pass_key(target, payload)] = time.time()
        (root / PASSES).write_text(json.dumps(live, ensure_ascii=False), encoding="utf-8")
        return True
    except OSError:
        return False


if __name__ == "__main__":
    sys.exit(main())
