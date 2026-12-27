#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for safecall. Run: python3 -m unittest discover tests

These are written to FAIL if the thing they watch stops working - a check that cannot fail is
decoration. See CONTRIBUTING.md.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# A run with PYTHONIOENCODING=cp1252 imitates a Windows console: the scripts then write cp1252, so the
# test reads their output the same way (a text=True run would otherwise decode it with the Mac's UTF-8).
_ENC = (os.environ.get("PYTHONIOENCODING") or "").split(":")[0] or None


def _sub_run(*args, **kwargs):
    if _ENC and kwargs.get("text"):
        kwargs.pop("text")
        kwargs.setdefault("encoding", _ENC)
        kwargs.setdefault("errors", "replace")
    return subprocess.run(*args, **kwargs)


HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"
SNAP = SCRIPTS / "snapshot.py"
GUARD = SCRIPTS / "guard.py"
STATE = SCRIPTS / "state.py"
LANG_DIR = HERE.parent / "lang"
FIXTURES = HERE / "fixtures"


def _load_lang(code):
    """lang/<code>.json, parsed. Every language-specific word or legacy name a test needs
    comes from here (or from tests/fixtures/<code>/) rather than being spelled out in this
    file, which is not itself a language place - see scripts/check_language.py."""
    return json.loads((LANG_DIR / f"{code}.json").read_text(encoding="utf-8"))


def _load_fixture(lang, name):
    return json.loads((FIXTURES / lang / f"{name}.json").read_text(encoding="utf-8"))


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="safecall-test-"))
        self.home = self.tmp / "safecall-home"
        self.work = self.tmp / "work"
        self.work.mkdir(parents=True)
        self.env = dict(os.environ, SAFECALL_HOME=str(self.home))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def snap(self, *args):
        return _sub_run([sys.executable, str(SNAP), *args],
                              capture_output=True, text=True, env=self.env, cwd=str(self.work))

    def guard(self, tool, path, session="conversation-1"):
        """One PreToolUse call. `session` is the conversation, as Claude Code passes it."""
        payload = json.dumps({"tool_name": tool, "session_id": session,
                              "tool_input": {"file_path": str(path)}})
        done = _sub_run([sys.executable, str(GUARD)], input=payload,
                              capture_output=True, text=True, env=self.env, cwd=str(self.work))
        return blocked_as_two(done)


def blocked_as_two(done):
    """The guard blocks with a "deny" decision on stdout and exit 0 (02.10.2026; exit 2 made Claude Code show the
    whole two-line hook command before the reason). The tests below were written for "2 and stderr": a deny is
    read back into that shape here, and only a well-formed deny counts - nothing else on stdout is a block."""
    if done.returncode != 0 or not done.stdout.lstrip().startswith("{"):
        return done
    decision = json.loads(done.stdout)["hookSpecificOutput"]
    assert decision["hookEventName"] == "PreToolUse" and decision["permissionDecision"] == "deny", decision
    return subprocess.CompletedProcess(done.args, 2, "", decision["permissionDecisionReason"] + "\n")


class TestSnapshot(Base):
    def test_secret_names_are_refused_in_the_languages_the_person_writes_in(self):
        """A copy of a secret is a second secret - in every language, not only English.

        This guard was English-only until 26.09.2026. The person this plugin is written
        for does not know what a file extension is; they call the file by a word in their
        own language (the sample names below live in tests/fixtures/ru/, a language place -
        see scripts/check_language.py). Found by running it: a Russian-named password file
        was copied and nothing was said.
        """
        ru = _load_fixture("ru", "secret_samples")
        ordinary = self.work / ru["ordinary_file"]
        ordinary.write_text(ru["ordinary_content"], encoding="utf-8")

        secrets = list(ru["legacy_secret_names"]) + [
                   "senhas.txt", "claves.docx", "contrasenas.txt", "chaves.txt",
                   "passwords.txt", "secret-notes.txt"]
        for name in secrets:
            (self.work / name).write_text("Qwerty!2026", encoding="utf-8")

        paths = [str(ordinary)] + [str(self.work / n) for n in secrets]
        out = self.snap("save", *paths, "--folder", str(self.work))
        self.assertEqual(out.returncode, 0, out.stderr)

        copied = {p.name for p in self.home.rglob("*") if p.is_file()}
        for name in secrets:
            self.assertNotIn(name, copied,
                             "%s was copied — a copy of a secret is a second secret" % name)
        self.assertIn(ru["ordinary_file"], copied, "an ordinary file must still be copied")

    def test_secret_detection_sample_per_language(self):
        """One natural secret-named file per language must be refused - every language is
        equal (en/es/pt/ru/uk), none hardcoded in this file - see lang/*.json and
        tests/fixtures/ru|uk/secret_samples.json."""
        samples = {
            "en": "my-password.txt",
            "es": "mi-contrasena-nueva.txt",
            "pt": "minha-senha-nova.txt",
            "ru": _load_fixture("ru", "secret_samples")["sample_secret_name"],
            "uk": _load_fixture("uk", "secret_samples")["sample_secret_name"],
        }
        ordinary = self.work / "notes.txt"
        ordinary.write_text("x", encoding="utf-8")
        paths = [str(ordinary)]
        for name in samples.values():
            (self.work / name).write_text("x", encoding="utf-8")
            paths.append(str(self.work / name))

        out = self.snap("save", *paths, "--folder", str(self.work))
        self.assertEqual(out.returncode, 0, out.stderr)
        copied = {p.name for p in self.home.rglob("*") if p.is_file()}
        for lang, name in samples.items():
            self.assertNotIn(name, copied,
                             "%s (%s sample) was copied — a copy of a secret is a second "
                             "secret" % (name, lang))
        self.assertIn("notes.txt", copied, "an ordinary file must still be copied")

    def test_save_and_restore_round_trip(self):
        f = self.work / "letter.txt"
        f.write_text("first version", encoding="utf-8")
        self.assertEqual(self.snap("save", str(f), "--folder", str(self.work)).returncode, 0)

        f.write_text("corrupted", encoding="utf-8")
        out = self.snap("restore", "--yes", "--folder", str(self.work))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(f.read_text(encoding="utf-8"), "first version")

    def test_restore_without_yes_changes_nothing(self):
        f = self.work / "letter.txt"
        f.write_text("original", encoding="utf-8")
        self.snap("save", str(f), "--folder", str(self.work))
        f.write_text("new", encoding="utf-8")

        self.snap("restore", "--folder", str(self.work))
        self.assertEqual(f.read_text(encoding="utf-8"), "new",
                         "without --yes, restore must only show, never touch the file")

    def test_undo_is_itself_undoable(self):
        f = self.work / "letter.txt"
        f.write_text("A", encoding="utf-8")
        self.snap("save", str(f), "--folder", str(self.work))
        f.write_text("B", encoding="utf-8")
        self.snap("restore", "--yes", "--folder", str(self.work))
        self.assertEqual(f.read_text(encoding="utf-8"), "A")
        # B must have been copied before being overwritten, so it can come back.
        out = self.snap("list", "--folder", str(self.work))
        self.assertGreaterEqual(out.stdout.count("\n  "), 2,
                                "restore must itself copy what it is about to overwrite")

    def test_secret_named_file_is_never_copied(self):
        for name in (".env", "my-password.txt", "id_rsa", "server.key"):
            with self.subTest(name=name):
                f = self.work / name
                f.write_text("s3cret", encoding="utf-8")
                out = self.snap("save", str(f), "--folder", str(self.work))
                self.assertNotIn("Copy made", out.stdout,
                                 f"{name} was copied, and it should not have been")

    def test_symlink_is_not_copied(self):
        real = self.work / "real.txt"
        real.write_text("x", encoding="utf-8")
        link = self.work / "shortcut.txt"
        link.symlink_to(real)
        out = self.snap("save", str(link), "--folder", str(self.work))
        self.assertNotIn("Copy made", out.stdout)

    def test_covered_says_yes_only_after_a_save(self):
        f = self.work / "letter.txt"
        f.write_text("x", encoding="utf-8")
        self.assertEqual(self.snap("covered", str(f), "--folder", str(self.work)).returncode, 1)
        self.snap("save", str(f), "--folder", str(self.work))
        self.assertEqual(self.snap("covered", str(f), "--folder", str(self.work)).returncode, 0)

    # ── Legacy snapshots (safecall <= 0.1.0, before the Russian->English rename) ────────────
    #
    # The old Russian metadata file name and keys were renamed to `snapshot.json` / English
    # keys (the old names live in lang/ru.json's "legacy" section, not here - see
    # scripts/snapshot.py). A person who already has copies made by the old version must not
    # lose them on upgrade: list, restore and covered must still read a snapshot in the old
    # shape. New snapshots are always written in the new shape - only reading looks back.

    def _make_legacy_snapshot(self, *files):
        """Make one real snapshot (so the directory/slug are exactly what the real code would
        use), then rewrite its metadata file into the pre-rename shape (Russian meta file name
        and keys, loaded from lang/ru.json's "legacy" section)."""
        legacy_cfg = _load_lang("ru")["legacy"]
        mk, ek = legacy_cfg["meta_keys"], legacy_cfg["entry_keys"]
        out = self.snap("save", *[str(f) for f in files], "--folder", str(self.work))
        self.assertEqual(out.returncode, 0, out.stderr)
        slug_dirs = [d for d in (self.home / "copies").iterdir() if d.is_dir()]
        self.assertEqual(len(slug_dirs), 1, "expected exactly one work-folder slug directory")
        shot_dirs = [d for d in slug_dirs[0].iterdir() if d.is_dir()]
        self.assertEqual(len(shot_dirs), 1, "expected exactly one snapshot directory")
        shot_dir = shot_dirs[0]
        meta = json.loads((shot_dir / "snapshot.json").read_text(encoding="utf-8"))
        legacy = {
            mk["when"]: meta["when"], mk["folder"]: meta["folder"],
            mk["files"]: [{ek["file"]: e["file"], ek["inside"]: e["inside"], ek["bytes"]: e["bytes"]}
                          for e in meta["files"]],
            mk["skipped"]: meta["skipped"],
        }
        (shot_dir / legacy_cfg["meta_file_name"]).write_text(
            json.dumps(legacy, ensure_ascii=False, indent=2), encoding="utf-8")
        (shot_dir / "snapshot.json").unlink()
        return shot_dir

    def test_legacy_snapshot_is_listed_covered_and_restorable(self):
        """A copy made by the pre-rename version must still work end to end after upgrading."""
        f = self.work / "letter.txt"
        f.write_text("first version", encoding="utf-8")
        self._make_legacy_snapshot(f)

        out = self.snap("list", "--folder", str(self.work))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("letter.txt", out.stdout, "a legacy snapshot must appear in the list")

        self.assertEqual(self.snap("covered", str(f), "--folder", str(self.work)).returncode, 0,
                         "a legacy snapshot must count as covering the file")

        f.write_text("corrupted", encoding="utf-8")
        out = self.snap("restore", "--yes", "--folder", str(self.work))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(f.read_text(encoding="utf-8"), "first version",
                         "restore must work from a legacy snapshot")

    def test_restore_of_an_old_snapshot_does_not_delete_it_first(self):
        """Pre-existing bug, found while adding legacy reading (not specific to the rename):
        `restore` backs up the current state before overwriting, and that backup save used to
        prune the ENTIRE folder of old/excess snapshots - including the one `restore` was in
        the middle of reading from, if it happened to be older than the 14-day keep window.
        That made restoring an old copy silently restore nothing ("Restored 0 file(s)").
        """
        f = self.work / "letter.txt"
        f.write_text("first version", encoding="utf-8")
        shot_dir = self._make_legacy_snapshot(f)

        # Backdate the snapshot well past KEEP_DAYS (14), the way a snapshot genuinely made
        # before an upgrade would be by the time somebody gets around to restoring it.
        old_name = "2020-01-01_00-00-00"
        old_dir = shot_dir.parent / old_name
        shot_dir.rename(old_dir)
        legacy_cfg = _load_lang("ru")["legacy"]
        meta_name = legacy_cfg["meta_file_name"]
        legacy_meta = json.loads((old_dir / meta_name).read_text(encoding="utf-8"))
        legacy_meta[legacy_cfg["meta_keys"]["when"]] = old_name
        (old_dir / meta_name).write_text(json.dumps(legacy_meta, ensure_ascii=False, indent=2),
                                         encoding="utf-8")

        f.write_text("corrupted", encoding="utf-8")
        out = self.snap("restore", "--yes", "--folder", str(self.work))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(f.read_text(encoding="utf-8"), "first version",
                         "restoring an old snapshot must not delete it before reading it")
        self.assertTrue(old_dir.exists(), "the snapshot just restored from must survive the restore")


class TestGuard(Base):
    def test_makes_the_copy_itself_and_allows(self):
        """The main promise: the edit goes through, and a copy already exists by then.

        The first version blocked instead and printed the person a command. The round of
        criticism killed that design with two scenarios: Poly A1's own coach appends to a state
        file every evening, and from the second evening on the guard was stopping exactly the
        action that ends an evening well.
        """
        f = self.work / "contract.txt"
        f.write_text("important", encoding="utf-8")
        out = self.guard("Write", f)
        self.assertEqual(out.returncode, 0,
                         "the edit must not be blocked: the guard makes the copy itself")
        self.assertEqual(self.snap("covered", str(f), "--folder", str(self.work)).returncode, 0,
                         "a copy must exist after the hook runs")

    def test_never_stops_the_evening_note(self):
        """The state file the coach appends to every evening must never meet a block - in
        any language. Names come from guard.state_file_names() (one per lang/<code>.json),
        not spelled out here."""
        guard_mod = _load_module("guard", GUARD)
        names = guard_mod.state_file_names()
        self.assertGreaterEqual(len(names), 5, "expected a state_file entry per language")
        for lang, name in names.items():
            with self.subTest(lang=lang, name=name):
                f = self.work / name
                f.write_text("yesterday's content", encoding="utf-8")
                self.assertEqual(self.guard("Edit", f).returncode, 0)
        for lang, legacy in guard_mod.legacy_state_file_names().items():
            for name in legacy:
                with self.subTest(lang=lang, legacy=name):
                    f = self.work / name
                    f.write_text("an old evening's content", encoding="utf-8")
                    self.assertEqual(self.guard("Edit", f).returncode, 0)

    def test_state_file_is_next_md_in_every_language(self):
        guard_mod = _load_module("guard", GUARD)
        names = guard_mod.state_file_names()
        self.assertEqual(set(names.values()), {"NEXT.md"},
                         "every language writes NEXT.md, the same name Poly A1 uses")
        legacy = guard_mod.legacy_state_file_names()
        self.assertEqual(sorted(legacy), ["es", "pt", "ru", "uk"],
                         "the old localized names stay recognized for reading")
        for code, old in legacy.items():
            self.assertNotIn("NEXT.md", old, code)

    def test_state_file_reads_legacy_only_when_next_md_is_absent(self):
        guard_mod = _load_module("guard", GUARD)
        folder = self.work / "evening"
        folder.mkdir()
        self.assertEqual(guard_mod.state_file(folder), folder / "NEXT.md",
                         "nothing there yet: a new file goes to NEXT.md")
        old_name = guard_mod.legacy_state_file_names()["es"][0]
        (folder / old_name).write_text("old", encoding="utf-8")
        self.assertEqual(guard_mod.state_file(folder), folder / old_name,
                         "an existing user's legacy file must still be found")
        (folder / "NEXT.md").write_text("new", encoding="utf-8")
        self.assertEqual(guard_mod.state_file(folder), folder / "NEXT.md",
                         "NEXT.md wins over a legacy file")

    def test_allows_a_brand_new_file(self):
        out = self.guard("Write", self.work / "does-not-exist-yet.txt")
        self.assertEqual(out.returncode, 0, "a new file has nothing to lose — must not be blocked")

    def test_allows_when_a_copy_already_exists(self):
        f = self.work / "contract.txt"
        f.write_text("important", encoding="utf-8")
        self.snap("save", str(f), "--folder", str(self.work))
        self.assertEqual(self.guard("Write", f).returncode, 0)

    def test_blocks_only_what_cannot_be_copied(self):
        """The one case for refusal: the copy could not be made, so the edit would be one-way."""
        f = self.work / "server.key"          # name says "key" — copying this is refused on purpose
        f.write_text("secret", encoding="utf-8")
        out = self.guard("Write", f)
        self.assertEqual(out.returncode, 2)
        self.assertIn("could not copy", out.stderr)

    def test_refusal_message_is_in_english(self):
        """The script's own refusal text is English by default; the skill that calls it is the
        one that tells Claude to relay it in the person's own language.
        """
        f = self.work / "server.key"
        f.write_text("secret", encoding="utf-8")
        err = self.guard("Write", f).stderr
        self.assertIn("could not copy", err)
        self.assertIn("THEIR language", err,
                      "the message must tell Claude to relay this in the person's own language")

    # ── The pass: how long "yes, change it without a copy" lasts ────────────────────────────
    #
    # There used to be one test here - `test_second_attempt_passes_after_the_person_was_asked`.
    # It took `server.key` (a name that is NEVER copied, on purpose) and pinned down that the
    # second attempt goes through. It checked something true, but it hid a far more important
    # lie: the same permanent pass was also given to an ordinary document whose copy failed ONCE,
    # by accident. The decision of the council of AIs on 26.09.2026 was: fix it, and split it.
    # The four tests below are each written so they can go red, and each one says in itself what
    # makes it go red.

    def test_one_failed_copy_does_not_disable_copies(self):
        """A copy failed once — the file must be protected again as soon as it can be.

        Goes red on the code before 26.09.2026: there, the path went into `uncopyable.txt`
        forever, and the third attempt skipped the copy silently - "copied" never appeared in
        the reply.
        """
        f = self.work / "contract.txt"
        f.write_bytes(b"x" * (6 * 1024 * 1024))       # over 5 MB — cannot be copied
        self.assertEqual(self.guard("Write", f).returncode, 2, "no copy exists — must stop")
        self.assertEqual(self.guard("Write", f).returncode, 0,
                         "the person was asked — now let it through")

        f.write_text("now small", encoding="utf-8")    # the reason for the failure is gone
        out = self.guard("Write", f)
        self.assertEqual(out.returncode, 0)
        self.assertIn(f'copied "{f.name}"', out.stdout,
                      "the reason for the failure is gone — the guard must copy again, not stay silent")

    def test_secret_pass_lasts_the_conversation(self):
        """A secret is never copied, so its pass lasts the whole conversation.

        Goes red if the pass is made one-shot: the third attempt would then return 2.
        """
        f = self.work / "server.key"
        f.write_text("secret", encoding="utf-8")
        self.assertEqual(self.guard("Write", f).returncode, 2)
        self.assertEqual(self.guard("Write", f).returncode, 0)
        self.assertEqual(self.guard("Write", f).returncode, 0,
                         "the person was asked once — must not be asked again in the same conversation")

    def test_pass_does_not_cross_conversations(self):
        """A new conversation asks again: whoever answered before may not be who is sitting
        there now.

        Goes red on the code before 26.09.2026, and on any version where the pass is keyed by
        path alone.
        """
        f = self.work / "server.key"
        f.write_text("secret", encoding="utf-8")
        self.assertEqual(self.guard("Write", f, session="conversation-A").returncode, 2)
        self.assertEqual(self.guard("Write", f, session="conversation-A").returncode, 0)
        self.assertEqual(self.guard("Write", f, session="conversation-B").returncode, 2,
                         "this other conversation was never asked — it must be asked")

    def test_guard_never_blocks_forever_when_its_own_home_is_broken(self):
        """Its own home folder is unreachable — the guard lets the edit through and says so,
        instead of locking the work forever.

        Without this, one disk failure would stop EVERY edit: no copy can be made, nowhere to
        write the pass, and repeating the edit does not help. The "fail open" rule is in
        guard.py's header. Goes red if a block is brought back when writing the pass fails.
        """
        broken = self.tmp / "not-a-folder"
        broken.write_text("I am a file, not a folder", encoding="utf-8")
        env = dict(os.environ, SAFECALL_HOME=str(broken))
        f = self.work / "contract.txt"
        f.write_text("important", encoding="utf-8")
        payload = json.dumps({"tool_name": "Write", "session_id": "conversation-1",
                              "tool_input": {"file_path": str(f)}})
        out = _sub_run([sys.executable, str(GUARD)], input=payload,
                             capture_output=True, text=True, env=env, cwd=str(self.work))
        self.assertEqual(out.returncode, 0, "the guard has no right to lock the work forever")
        self.assertIn("WITH NO COPY", out.stdout, "it went through with no copy — the person is told")

    def test_never_blocks_reading(self):
        f = self.work / "contract.txt"
        f.write_text("important", encoding="utf-8")
        for tool in ("Read", "Grep", "Glob", "Bash"):
            with self.subTest(tool=tool):
                self.assertEqual(self.guard(tool, f).returncode, 0)

    def test_fails_open_on_unreadable_input(self):
        out = _sub_run([sys.executable, str(GUARD)], input="not json",
                             capture_output=True, text=True, env=self.env)
        self.assertEqual(out.returncode, 0, "the guard has no right to break the session")


class TestState(Base):
    def test_now_prints_a_real_year(self):
        from datetime import datetime
        out = _sub_run([sys.executable, str(STATE), "now"],
                             capture_output=True, text=True, env=self.env)
        self.assertEqual(out.returncode, 0)
        self.assertIn(str(datetime.now().year), out.stdout)

    def test_note_round_trip(self):
        _sub_run([sys.executable, str(STATE), "save", "--folder", str(self.work),
                        "--done", "read the contract", "--next", "write the reply"],
                       capture_output=True, text=True, env=self.env)
        out = _sub_run([sys.executable, str(STATE), "show", "--folder", str(self.work)],
                             capture_output=True, text=True, env=self.env)
        self.assertIn("read the contract", out.stdout)
        self.assertIn("write the reply", out.stdout)

    def test_no_note_says_first_time(self):
        out = _sub_run([sys.executable, str(STATE), "show", "--folder", str(self.work)],
                             capture_output=True, text=True, env=self.env)
        self.assertIn("first time", out.stdout)

    # ── Legacy notes (safecall <= 0.1.0, before the Russian->English rename) ────────────────
    #
    # The old Russian notes folder name and keys were renamed to `notes/` / English keys (the
    # old names live in lang/ru.json's "legacy" section, not here - see scripts/state.py). A
    # person who already has a "where we stopped" note from the old version must still see it.

    def _make_legacy_note(self, **fields):
        """Write one real note (so the file name - folder slug plus hash - is exactly what the
        real code would use), then move it into the pre-rename location (Russian folder name
        and keys, loaded from lang/ru.json's "legacy" section)."""
        legacy_cfg = _load_lang("ru")["legacy"]
        nk = legacy_cfg["note_keys"]
        args = [sys.executable, str(STATE), "save", "--folder", str(self.work)]
        for k, v in fields.items():
            args += [f"--{k}", v]
        out = _sub_run(args, capture_output=True, text=True, env=self.env)
        self.assertEqual(out.returncode, 0, out.stderr)
        notes = list((self.home / "notes").iterdir())
        self.assertEqual(len(notes), 1, "expected exactly one note file")
        note_path = notes[0]
        data = json.loads(note_path.read_text(encoding="utf-8"))
        legacy = {nk["when"]: data["when"], nk["folder"]: data["folder"], nk["done"]: data["done"],
                  nk["left"]: data["left"], nk["next"]: data["next"], nk["traps"]: data["traps"]}
        legacy_dir = self.home / legacy_cfg["notes_dir_name"]
        legacy_dir.mkdir(parents=True, exist_ok=True)
        (legacy_dir / note_path.name).write_text(
            json.dumps(legacy, ensure_ascii=False, indent=2), encoding="utf-8")
        note_path.unlink()
        return legacy_dir / note_path.name

    def test_legacy_note_is_shown_when_no_new_note_exists(self):
        self._make_legacy_note(done="read the contract", left="send it",
                               next="attach the receipt", traps="the deadline is Friday")
        out = _sub_run([sys.executable, str(STATE), "show", "--folder", str(self.work)],
                             capture_output=True, text=True, env=self.env)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("read the contract", out.stdout)
        self.assertIn("send it", out.stdout)
        self.assertIn("attach the receipt", out.stdout)
        self.assertIn("the deadline is Friday", out.stdout)

    def test_new_note_is_preferred_over_a_legacy_one(self):
        self._make_legacy_note(done="old legacy work", left="old left", next="old next")
        _sub_run([sys.executable, str(STATE), "save", "--folder", str(self.work),
                        "--done", "new current work", "--next", "new next"],
                       capture_output=True, text=True, env=self.env)
        out = _sub_run([sys.executable, str(STATE), "show", "--folder", str(self.work)],
                             capture_output=True, text=True, env=self.env)
        self.assertIn("new current work", out.stdout)
        self.assertNotIn("old legacy work", out.stdout,
                         "a current note must win over a legacy one for the same folder")


class TestNamedFiles(Base):
    """A file named in an answer must actually exist. This checks the claim against the disk."""

    def paths(self, text, folder=None):
        return _sub_run(
            [sys.executable, str(SCRIPTS / "paths.py"), "--folder", str(folder or self.work),
             "--text", text],
            capture_output=True, text=True, env=self.env)

    def test_existing_file_passes(self):
        (self.work / "contract.pdf").write_text("x", encoding="utf-8")
        out = self.paths("I read contract.pdf, and everything there is in order.")
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertIn("exists: contract.pdf", out.stdout)

    def test_invented_file_is_caught(self):
        (self.work / "contract.pdf").write_text("x", encoding="utf-8")
        out = self.paths("There is a contract-2024.pdf in your folder, and it says…")
        self.assertEqual(out.returncode, 1, "an invented file must be caught")
        self.assertIn("MISSING: contract-2024.pdf", out.stdout)

    def test_file_one_folder_down_is_found_not_denied(self):
        """The file exists, just deeper. Saying "there is no such file" is also a wrong answer."""
        sub = self.work / "Documents"
        sub.mkdir()
        (sub / "invoice.pdf").write_text("x", encoding="utf-8")
        out = self.paths("Take a look at invoice.pdf")
        self.assertEqual(out.returncode, 0)
        self.assertIn("Documents", out.stdout)

    def test_urls_and_versions_are_not_files(self):
        out = self.paths("Open https://polyhelper.ai/en.zip, version 2.1.283, those are not files.")
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertIn("No file was named", out.stdout)

    def test_a_bare_url_gives_no_file_candidates(self):
        """Checked on the candidates themselves: nothing from an address reaches the disk lookup."""
        spec = importlib.util.spec_from_file_location("safecall_paths", SCRIPTS / "paths.py")
        paths = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(paths)
        for text in ("https://polyhelper.ai/en.zip",
                     "<https://polyhelper.ai/en.zip>",
                     "[the kit](https://polyhelper.ai/en.zip)",
                     '"https://polyhelper.ai/my file.pdf"',
                     "HTTP://POLYHELPER.AI/EN.ZIP.",
                     "https://polyhelper.ai:8080/(v2)/get?f=report.pdf"):
            self.assertEqual(paths.candidates(text), [], text)
        self.assertEqual(paths.candidates("See https://polyhelper.ai/en.zip and class/worksheet.txt."),
                         ["class/worksheet.txt"])

    def test_file_at_explicit_relative_path_is_found(self):
        for text, shown in (("Open class/worksheet.txt.", "class/worksheet.txt"),
                            ("Open class/lesson/worksheet.txt.", "class/lesson/worksheet.txt"),
                            ("Open ./class/worksheet.txt.", "./class/worksheet.txt")):
            (self.work / "class" / "lesson").mkdir(parents=True, exist_ok=True)
            (self.work / "class" / "worksheet.txt").write_text("q", encoding="utf-8")
            (self.work / "class" / "lesson" / "worksheet.txt").write_text("q", encoding="utf-8")
            out = self.paths(text)
            self.assertEqual(out.returncode, 0, out.stdout)
            self.assertIn("exists: " + shown, out.stdout)
            self.assertNotIn("MISSING", out.stdout)
            self.assertNotIn("exists: worksheet.txt", out.stdout)

    def test_windows_backslash_path_is_found(self):
        (self.work / "class" / "lesson").mkdir(parents=True)
        (self.work / "class" / "lesson" / "worksheet.txt").write_text("q", encoding="utf-8")
        out = self.paths("Open class\\lesson\\worksheet.txt.")
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertIn("exists: class\\lesson\\worksheet.txt", out.stdout)

    def test_windows_backslash_path_of_another_folder_is_missing(self):
        (self.work / "class").mkdir()
        (self.work / "teacher").mkdir()
        (self.work / "teacher" / "answers.txt").write_text("a", encoding="utf-8")
        out = self.paths("Open class\\answers.txt.")
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("MISSING: class\\answers.txt", out.stdout)

    def test_fenced_path_with_spaces_is_one_file(self):
        folder = self.work / "my folder" / "sub dir"
        folder.mkdir(parents=True)
        (folder / "a b.txt").write_text("x", encoding="utf-8")
        out = self.paths('Open "my folder/sub dir/a b.txt" now.')
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertIn("exists: my folder/sub dir/a b.txt", out.stdout)
        self.assertIn("files named: 1", out.stdout)

    def test_another_copy_does_not_satisfy_an_explicit_path(self):
        (self.work / "class").mkdir()
        teacher = self.work / "teacher"
        teacher.mkdir()
        file = teacher / "answers.txt"
        file.write_text("answers", encoding="utf-8")
        out = self.paths("Open class/answers.txt.")
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("MISSING: class/answers.txt", out.stdout)
        self.assertIn(str(file.resolve()), out.stdout)   # the checker prints the resolved path (a Windows temp folder has a short and a long name)

    def test_invented_file_in_a_real_folder_is_still_caught(self):
        (self.work / "class").mkdir()
        (self.work / "class" / "worksheet.txt").write_text("q", encoding="utf-8")
        out = self.paths("Open class/answers.txt.")
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("MISSING: class/answers.txt", out.stdout)

    def test_a_path_that_leaves_the_folder_is_still_reported_as_it_was(self):
        """Same outcome as before the relative-path fix: ../ is looked up where it points."""
        outside = self.tmp / "outside.txt"
        outside.write_text("x", encoding="utf-8")
        out = self.paths("Open ../outside.txt and ../nothing-here.txt.")
        self.assertIn("exists: ../outside.txt", out.stdout)
        self.assertIn("MISSING: ../nothing-here.txt", out.stdout)
        (self.work / "class").mkdir()
        out = self.paths("Open class/../../outside.txt.")
        self.assertIn("exists: class/../../outside.txt", out.stdout)

    def test_absolute_path_is_looked_up_as_given(self):
        real = self.work / "real.txt"
        real.write_text("x", encoding="utf-8")
        out = self.paths(f"Open {real} and {self.work}/ghost.txt.")
        self.assertIn(f"exists: {real}", out.stdout)
        self.assertIn(f"MISSING: {self.work}/ghost.txt", out.stdout)
        self.assertNotIn("exists: real.txt", out.stdout)

    @unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
    def test_symlinks_are_followed_as_before_and_dangling_ones_are_missing(self):
        (self.work / "real").mkdir()
        (self.work / "real" / "w.txt").write_text("x", encoding="utf-8")
        os.symlink(self.work / "real", self.work / "link")
        os.symlink(self.work / "nowhere.txt", self.work / "dangling.txt")
        out = self.paths("Open link/w.txt and dangling.txt.")
        self.assertIn("exists: link/w.txt", out.stdout)
        self.assertIn("MISSING: dangling.txt", out.stdout)

    def test_text_with_no_filenames_says_so(self):
        out = self.paths("Just an answer with no file name in it at all.")
        self.assertEqual(out.returncode, 0)
        self.assertIn("No file was named", out.stdout)

    def test_quoted_names_are_seen(self):
        (self.work / "letter.txt").write_text("x", encoding="utf-8")
        out = self.paths('I opened "letter.txt" and read it.')
        self.assertIn("exists: letter.txt", out.stdout)


class TestLangFiles(unittest.TestCase):
    """lang/<code>.json: every language loads, and is equal - none of them is "the" language
    the others are a localization of. See scripts/check_language.py and CONTRIBUTING.md."""

    def test_every_language_file_loads_and_has_the_shared_shape(self):
        codes = sorted(p.stem for p in LANG_DIR.glob("*.json"))
        self.assertEqual(codes, ["en", "es", "pt", "ru", "uk"],
                         "expected exactly these five language files")
        for code in codes:
            with self.subTest(lang=code):
                data = _load_lang(code)
                self.assertIn("state_file", data, "%s is missing state_file" % code)
                self.assertTrue(data["state_file"], "%s has an empty state_file" % code)
                self.assertEqual(data["state_file"], "NEXT.md", code)
                self.assertIn("secret_words", data, "%s is missing secret_words" % code)
                self.assertTrue(data["secret_words"], "%s has no secret words at all" % code)

    def test_ru_carries_the_legacy_section_no_other_language_needs(self):
        ru = _load_lang("ru")
        legacy = ru["legacy"]
        for key in ("meta_file_name", "meta_keys", "entry_keys", "notes_dir_name", "note_keys"):
            self.assertIn(key, legacy)
        self.assertNotIn("legacy", _load_lang("en"))


class TestWindowsConsoleAndDrivePaths(Base):
    """0.1.15, from a Windows 11 / Python 3.10 run: the console is cp1252 there, and a drive letter was lost."""

    def run_cp1252(self, script, *args, stdin=None):
        env = dict(self.env, PYTHONIOENCODING="cp1252")
        env.pop("PYTHONUTF8", None)
        return _sub_run([sys.executable, str(SCRIPTS / script), *args], input=stdin,
                              capture_output=True, env=env, cwd=str(self.work))

    def assertNoEncodingCrash(self, done):
        err = done.stderr.decode("cp1252", "replace")
        self.assertNotIn("UnicodeEncodeError", err, err)
        self.assertNotIn("Traceback", err, err)

    def test_paths_arrow_survives_a_cp1252_console(self):
        (self.work / "Documents").mkdir()
        (self.work / "Documents" / "invoice.pdf").write_text("x", encoding="utf-8")
        done = self.run_cp1252("paths.py", "--folder", str(self.work), "--text", "Take a look at invoice.pdf")
        self.assertNoEncodingCrash(done)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(b"exists: invoice.pdf", done.stdout)

    def test_paths_name_cp1252_cannot_show_survives(self):
        name = "\u03b1\u03b2\u03b3.txt"          # Greek: not in cp1252
        (self.work / name).write_text("x", encoding="utf-8")
        done = self.run_cp1252("paths.py", "--folder", str(self.work), "--text", "Open " + name)
        self.assertNoEncodingCrash(done)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_snapshot_and_state_survive_a_cp1252_console(self):
        name = "\u03b1\u03b2\u03b3.txt"
        (self.work / name).write_text("x", encoding="utf-8")
        for script, args in (("snapshot.py", ["save", name, "--folder", str(self.work)]),
                             ("snapshot.py", ["list", "--folder", str(self.work)]),
                             ("state.py", ["save", "--folder", str(self.work), "--done", "\u2192 " + name,
                                           "--left", "-", "--next", "\u2192 " + name]),
                             ("state.py", ["show", "--folder", str(self.work)]),
                             ("state.py", ["now"])):
            done = self.run_cp1252(script, *args)
            self.assertNoEncodingCrash(done)
            self.assertEqual(done.returncode, 0, (script, args, done.stderr))

    def test_guard_survives_a_cp1252_console(self):
        name = "\u03b1\u03b2\u03b3.txt"
        (self.work / name).write_text("x", encoding="utf-8")
        payload = json.dumps({"tool_name": "Edit", "session_id": "c1",
                              "tool_input": {"file_path": str(self.work / name)}}, ensure_ascii=False)
        done = self.run_cp1252("guard.py", stdin=payload.encode("utf-8"))
        self.assertNoEncodingCrash(done)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_check_language_survives_a_cp1252_console(self):
        done = self.run_cp1252("check_language.py")
        self.assertNoEncodingCrash(done)
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_check_language_works_without_git(self):
        """A plugin unpacked from its release zip has no .git (and the computer may have no git): the check
        walks the folder itself and gives the same answer."""
        root = self.tmp / "unpacked"
        shutil.copytree(HERE.parent, root, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        self.assertFalse((root / ".git").exists())
        env = dict(self.env, PYTHONIOENCODING="cp1252")
        env["PATH"] = os.devnull          # no git on the search path
        script = str(root / "scripts" / "check_language.py")
        done = subprocess.run([sys.executable, script], capture_output=True, env=env, cwd=str(root))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(b"0 file(s) with Cyrillic", done.stdout)
        # a Cyrillic file outside a language place is still found without git
        (root / "scripts" / "stray.txt").write_text("\u043f\u0440\u0438\u0432\u0435\u0442", encoding="utf-8")
        done = subprocess.run([sys.executable, script], capture_output=True, env=env, cwd=str(root))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn(b"stray.txt", done.stdout)

    def test_every_script_calls_safe_streams(self):
        for script in sorted(SCRIPTS.glob("*.py")):
            if script.name.startswith("_"):
                continue
            self.assertIn("safe_streams()", script.read_text(encoding="utf-8"), script.name)

    # -- a Windows path with its drive letter -------------------------------------------------

    def test_drive_letter_path_is_kept(self):
        paths = _load_module("paths_mod", SCRIPTS / "paths.py")
        from pathlib import PureWindowsPath
        for text, want in (("Open C:\\quiz\\real.txt now", "C:\\quiz\\real.txt"),
                           ("Open c:/quiz/real.txt.", "c:/quiz/real.txt"),
                           ("see: C:\\quiz\\real.txt, then", "C:\\quiz\\real.txt"),
                           ("path: D:\\Mark\\class\\worksheet.txt", "D:\\Mark\\class\\worksheet.txt"),
                           ("file:C:\\quiz\\real.txt", "C:\\quiz\\real.txt"),
                           ('"C:\\my folder\\a b.txt"', "C:\\my folder\\a b.txt")):
            got = paths.candidates(text)
            self.assertEqual(got, [want], text)
            self.assertEqual(PureWindowsPath(got[0]).drive, want[:2], "the drive letter must survive")
            self.assertTrue(PureWindowsPath(got[0]).is_absolute())

    def test_drive_letter_path_is_reported_with_its_letter(self):
        done = _sub_run([sys.executable, str(SCRIPTS / "paths.py"), "--folder", str(self.work),
                               "--text", "Open C:\\quiz\\real.txt now"],
                              capture_output=True, text=True, env=self.env)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("MISSING: C:\\quiz\\real.txt", done.stdout)

    def test_unc_path_is_kept(self):
        paths = _load_module("paths_mod", SCRIPTS / "paths.py")
        from pathlib import PureWindowsPath
        got = paths.candidates("Open \\\\server\\share\\quiz\\real.txt please")
        self.assertEqual(got, ["\\\\server\\share\\quiz\\real.txt"])
        self.assertEqual(PureWindowsPath(got[0]).drive, "\\\\server\\share")

    def test_colon_forms_that_are_not_drive_letters_work_as_before(self):
        paths = _load_module("paths_mod", SCRIPTS / "paths.py")
        self.assertEqual(paths.candidates("note: class/w.txt"), ["class/w.txt"])
        self.assertEqual(paths.candidates("word: ~/x.txt"), ["~/x.txt"])
        self.assertEqual(paths.candidates("note:/etc/hosts.txt"), ["/etc/hosts.txt"])
        self.assertEqual(paths.candidates("Open /x/y.txt, ~/a.md; ./b.py"), ["/x/y.txt", "~/a.md", "./b.py"])
        self.assertEqual(paths.candidates("Open quiz\\real.txt"), ["quiz\\real.txt"])
        got = paths.candidates("https://x.com/a.txt and host:8080/y.txt, localhost:3000")
        self.assertFalse(any(g[1:2] == ":" for g in got), got)
        self.assertNotIn("https:", " ".join(got))


if __name__ == "__main__":
    unittest.main()


def test_without_lang_files_legacy_names_never_collide_with_current_ones(tmp_path):
    """If lang/ is missing, the legacy names are absent (None), not a guess equal to a current name."""
    import importlib.util
    import shutil
    scripts = tmp_path / "scripts"
    shutil.copytree(Path(__file__).resolve().parent.parent / "scripts", scripts,
                    ignore=shutil.ignore_patterns("__pycache__"))
    names = {}
    for module in ("snapshot", "state"):
        spec = importlib.util.spec_from_file_location(f"bare_{module}", scripts / f"{module}.py")
        mod = importlib.util.module_from_spec(spec)
        import sys
        sys.path.insert(0, str(scripts))
        try:
            spec.loader.exec_module(mod)
        finally:
            sys.path.remove(str(scripts))
        names[module] = mod
    assert names["snapshot"].LEGACY_META_NAME is None
    assert names["state"].LEGACY_NOTES_DIR_NAME is None
