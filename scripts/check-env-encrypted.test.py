"""Tests for .claude/hooks/check-env-encrypted.py: it blocks a plain-text .env value, and it
refuses (never passes) when git can't list the files it should check.

Run: python3 scripts/check-env-encrypted.test.py  (make check runs it)
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / ".claude/hooks/check-env-encrypted.py"
# No personal git config and no inherited GIT_DIR/GIT_INDEX_FILE/GIT_WORK_TREE (set when run
# from inside a git hook), so the temp repos behave the same on every machine. The ceiling stops
# git from finding a repo above the temp dir, so GitCannotList really is outside a repository.
ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CEILING_DIRECTORIES": os.path.realpath(tempfile.gettempdir()),
}


def run(cwd, *args, stdin=None):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], cwd=cwd, env=ENV,
        capture_output=True, text=True, input=stdin,
    )


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, env=ENV, check=True, capture_output=True)


def temp_root(test):
    """A fresh temp directory, removed when the test ends."""
    d = tempfile.TemporaryDirectory()
    test.addCleanup(d.cleanup)
    return Path(d.name)


class StagedCheck(unittest.TestCase):
    def setUp(self):
        self.root = temp_root(self)
        git(self.root, "init", "-q")

    def stage(self, text):
        (self.root / ".env").write_text(text)
        # -f: a developer's global excludes file (~/.config/git/ignore, which GIT_CONFIG_GLOBAL
        # does not turn off) often ignores .env, and a plain `git add` would then fail.
        git(self.root, "add", "-f", ".env")

    def test_a_plain_text_value_blocks_the_commit(self):
        self.stage("API_TOKEN=plain-value\n")
        r = run(self.root, "--staged")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("API_TOKEN", r.stderr)

    def test_ciphertext_blank_and_public_key_pass(self):
        self.stage('API_TOKEN="encrypted:abc"\nEMPTY=\nDOTENV_PUBLIC_KEY=pub\n')
        r = run(self.root, "--staged")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_full_check_blocks_a_tracked_plain_text_value(self):
        self.stage("API_TOKEN=plain-value\n")
        r = run(self.root, "--check")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("FAIL", r.stdout)


class GitCannotList(unittest.TestCase):
    """Outside a git repository git can't list files: every mode must refuse, not pass."""

    def setUp(self):
        self.root = temp_root(self)
        (self.root / ".env").write_text("API_TOKEN=plain-value\n")

    def test_staged_refuses(self):
        r = run(self.root, "--staged")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("could not list the staged files", r.stderr)

    def test_full_check_refuses(self):
        r = run(self.root, "--check")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("could not list the tracked files", r.stdout)

    def test_edit_hook_refuses(self):
        r = run(self.root, stdin='{"tool_input": {"file_path": ".env"}}')
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("could not list the tracked files", r.stderr)


if __name__ == "__main__":
    unittest.main()
