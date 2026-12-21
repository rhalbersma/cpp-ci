#!/usr/bin/env python3
#          Copyright Rein Halbersma 2026.
# Distributed under the Boost Software License, Version 1.0.
#    (See accompanying file LICENSE_1_0.txt or copy at
#          http://www.boost.org/LICENSE_1_0.txt)

"""enqueue.py's checks and queue comment, and ci_local.py's green stamp, on a scratch repository without a network."""

import contextlib
import io
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import ci_local  # noqa: E402
import enqueue  # noqa: E402

HEAD = "0123456789abcdef0123456789abcdef01234567"


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


class Checks(unittest.TestCase):
    def test_a_green_topic_branch_passes(self):
        self.assertEqual(enqueue.check("claude/topic", "", HEAD, HEAD), [])

    def test_the_default_branch_and_a_detached_head_are_refused(self):
        self.assertIn("default branch", enqueue.check("main", "", HEAD, HEAD)[0])
        self.assertIn("detached", enqueue.check("", "", HEAD, HEAD)[0])

    def test_a_dirty_tree_is_refused(self):
        self.assertIn("uncommitted", enqueue.check("claude/topic", " M a.cpp", HEAD, HEAD)[0])

    def test_no_green_run_or_one_on_another_commit_is_refused(self):
        self.assertIn("no full", enqueue.check("claude/topic", "", HEAD, None)[0])
        self.assertIn("not HEAD 0123456", enqueue.check("claude/topic", "", HEAD, "f" * 40)[0])

    def test_the_comment_names_every_field_and_ends_with_the_footer(self):
        body = enqueue.comment("rhalbersma/xstd-ints", "claude/topic", HEAD, "session_x", "xstd-misc v1 tagged", "faster")
        for line in ("repo: rhalbersma/xstd-ints", "branch: claude/topic", f"sha: {HEAD}", "session: session_x",
                     "ci-local full: green", "depends: xstd-misc v1 tagged", "note: faster"):
            self.assertIn(line + "\n", body)
        self.assertTrue(body.endswith(enqueue.FOOTER))
        self.assertIn("depends: nothing\n", enqueue.comment("o/r", "b", HEAD, None, None, None))

    def test_origin_urls_and_the_steward_line(self):
        self.assertEqual(enqueue.repository("https://github.com/rhalbersma/xstd-ints"), "rhalbersma/xstd-ints")
        self.assertEqual(enqueue.repository("git@github.com:rhalbersma/xstd-ints.git"), "rhalbersma/xstd-ints")
        with self.assertRaises(enqueue.Refusal):
            enqueue.repository("https://example.com/o/r")
        self.assertEqual(enqueue.steward("The queue.\nsteward: session_01Ab\n"), "session_01Ab")
        self.assertEqual(enqueue.steward("Intro.\n\n**Steward session:** `session_01XzkX`\n"), "session_01XzkX")
        self.assertIsNone(enqueue.steward("no steward yet"))


class Stamp(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.directory.name)
        git(self.root, "init", "-q", "-b", "claude/topic")
        git(self.root, "remote", "add", "origin", "https://github.com/rhalbersma/xstd-ints")
        (self.root / "a.txt").write_text("a\n", encoding="utf-8")
        git(self.root, "add", "a.txt")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "a")
        self.head = subprocess.run(["git", "-C", str(self.root), "rev-parse", "HEAD"], capture_output=True, text=True,
                                   check=True).stdout.strip()

    def tearDown(self):
        self.directory.cleanup()

    def enqueue(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = enqueue.main(["--caller", str(self.root), "--dry-run"])
        return status, out.getvalue(), err.getvalue()

    def record(self, head):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            ci_local.record_green(self.root, head)

    def test_a_clean_green_run_lets_the_branch_queue(self):
        self.assertEqual(ci_local.clean_head(self.root), self.head)
        self.record(self.head)
        status, out, _ = self.enqueue()
        self.assertEqual(status, 0)
        self.assertIn(f"sha: {self.head}", out)
        self.assertIn("repo: rhalbersma/xstd-ints", out)

    def test_without_a_green_run_the_branch_does_not_queue(self):
        status, _, err = self.enqueue()
        self.assertEqual(status, 1)
        self.assertIn("no full tools/ci-local.sh run", err)

    def test_a_tree_dirtied_during_the_run_records_nothing(self):
        (self.root / "b.txt").write_text("b\n", encoding="utf-8")
        self.assertIsNone(ci_local.clean_head(self.root))
        self.record(self.head)
        self.assertIsNone(enqueue.green(self.root))

    def test_a_new_commit_after_the_green_run_does_not_queue(self):
        self.record(self.head)
        (self.root / "a.txt").write_text("b\n", encoding="utf-8")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-am", "b")
        status, _, err = self.enqueue()
        self.assertEqual(status, 1)
        self.assertIn("not HEAD", err)


if __name__ == "__main__":
    unittest.main()
