"""Tests for .claude/hooks/check-env-encrypted.py: it blocks a plain-text .env value in what a
commit holds, and it refuses (never passes) when git can't list or show the files it should
check.

Run: python3 scripts/check-env-encrypted.test.py  (make check runs it)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / ".claude/hooks/check-env-encrypted.py"
# No personal git config, and no inherited GIT_* settings (a git hook sets GIT_DIR and
# GIT_INDEX_FILE), so the temp repos behave the same on every machine. The ceiling stops git
# looking above the temp folder, so a temp folder inside some other repo can't make "not a repo"
# pass.
_TMP = tempfile.gettempdir()
ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CEILING_DIRECTORIES": os.pathsep.join(sorted({_TMP, os.path.realpath(_TMP)})),
}


def run(cwd, *args, stdin=None, env=ENV, script=SCRIPT):
    return subprocess.run(
        [sys.executable, str(script), *args], cwd=cwd, env=env,
        capture_output=True, text=True, input=stdin,
    )


def install(repo):
    """A copy of the script inside repo's .claude/hooks/: the edit hook judges only its own repo."""
    dest = repo / ".claude/hooks/check-env-encrypted.py"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(SCRIPT, dest)
    return dest


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, env=ENV, check=True, capture_output=True)


def temp_root(test):
    """A fresh temp folder, removed when the test ends."""
    d = tempfile.TemporaryDirectory()
    test.addCleanup(d.cleanup)
    return Path(d.name)


def hook_input(path, cwd=None):
    payload = {"hook_event_name": "PostToolUse", "tool_name": "Edit", "tool_input": {"file_path": str(path)}}
    if cwd is not None:
        payload["cwd"] = str(cwd)
    return json.dumps(payload)


class StagedCheck(unittest.TestCase):
    def setUp(self):
        self.root = temp_root(self)
        git(self.root, "init", "-q")

    def stage(self, text, name=".env"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        # -f: a personal excludes file (~/.config/git/ignore, which GIT_CONFIG_GLOBAL does not
        # turn off) often ignores .env, and a plain `git add` would then fail.
        git(self.root, "add", "-f", name)

    def test_a_plain_text_value_blocks_the_commit(self):
        self.stage("API_TOKEN=plain-value\n")
        r = run(self.root, "--staged")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("API_TOKEN", r.stderr)

    def test_ciphertext_blank_and_public_key_pass(self):
        self.stage('API_TOKEN="encrypted:abc"\nEMPTY=\nDOTENV_PUBLIC_KEY=pub\n')
        r = run(self.root, "--staged")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_staged_copy_is_checked_not_the_one_on_disk(self):
        self.stage("API_TOKEN=plain-value\n")
        (self.root / ".env").write_text('API_TOKEN="encrypted:abc"\n')
        r = run(self.root, "--staged")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("API_TOKEN", r.stderr)

    def test_a_staged_file_deleted_from_disk_is_still_checked(self):
        self.stage("API_TOKEN=plain-value\n")
        (self.root / ".env").unlink()
        r = run(self.root, "--staged")
        self.assertEqual(r.returncode, 1, r.stderr)

    def test_a_rename_into_a_dotenv_name_is_checked(self):
        self.stage("API_TOKEN=plain-value\n", name="notes.txt")
        git(self.root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "one")
        git(self.root, "mv", "notes.txt", ".env")
        r = run(self.root, "--staged")
        self.assertEqual(r.returncode, 1, r.stderr)

    def test_a_utf16_file_is_refused_not_read_as_empty(self):
        (self.root / ".env").write_bytes("API_TOKEN=plain-value\n".encode("utf-16"))
        git(self.root, "add", "-f", ".env")
        r = run(self.root, "--staged")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("not UTF-8", r.stderr)
        r = run(self.root, "--check")
        self.assertEqual(r.returncode, 1, r.stdout)

    def test_a_dotenv_under_a_non_ascii_folder_is_checked(self):
        self.stage("API_TOKEN=plain-value\n", name="café/.env")
        r = run(self.root, "--staged")
        self.assertEqual(r.returncode, 1, r.stderr)
        r = run(self.root, "--check")
        self.assertEqual(r.returncode, 1, r.stdout)

    def test_full_check_blocks_a_tracked_plain_text_value(self):
        self.stage("API_TOKEN=plain-value\n")
        r = run(self.root, "--check")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("FAIL", r.stdout)


class EditHook(unittest.TestCase):
    def setUp(self):
        self.repo = temp_root(self)
        git(self.repo, "init", "-q")
        (self.repo / "sub").mkdir()
        (self.repo / "sub/.env").write_text("API_TOKEN=plain-value\n")
        git(self.repo, "add", "-f", "sub/.env")
        self.script = install(self.repo)
        self.elsewhere = temp_root(self)

    def hook(self, cwd, stdin, env=ENV):
        return run(cwd, stdin=stdin, env=env, script=self.script)

    def test_an_edit_in_a_repo_is_checked_from_any_starting_folder(self):
        r = self.hook(self.elsewhere, hook_input(self.repo / "sub/.env"))
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("API_TOKEN", r.stderr)

    def test_a_relative_path_is_read_from_the_sessions_folder(self):
        r = self.hook(self.elsewhere, hook_input("sub/.env", cwd=self.repo))
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_an_edit_outside_any_repo_is_left_alone(self):
        (self.elsewhere / ".env").write_text("API_TOKEN=plain-value\n")
        r = self.hook(self.elsewhere, hook_input(self.elsewhere / ".env"))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_input_that_is_not_json_is_refused(self):
        r = self.hook(self.elsewhere, "not json")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("could not read one", r.stderr)

    def test_json_that_is_not_an_object_is_refused(self):
        hook = '"hook_event_name": "PostToolUse", '
        for text in ("[1, 2]", '"x"', "{" + hook + '"tool_input": ["a"]}', "{" + hook + '"tool_input": []}', "{" + hook + '"tool_input": ""}'):
            r = self.hook(self.elsewhere, text)
            self.assertEqual(r.returncode, 2, (text, r.stderr))
            self.assertIn("not an object", r.stderr)

    def test_a_missing_folder_falls_back_to_the_sessions_folder(self):
        r = self.hook(self.elsewhere, hook_input("gone/.env", cwd=self.repo))
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("API_TOKEN", r.stderr)

    def test_git_failing_is_refused_not_read_as_no_repo(self):
        env = {**ENV, "PATH": str(self.elsewhere)}  # no git on PATH
        r = self.hook(self.elsewhere, hook_input(self.repo / "sub/.env"), env=env)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("git failed or refused the folder", r.stderr)

    def test_a_translated_git_still_reads_as_not_a_repo(self):
        # git prints its errors in the user's language; the check runs git in the C locale.
        (self.elsewhere / ".env").write_text("API_TOKEN=plain-value\n")
        env = {**ENV, "LANG": "de_DE.UTF-8", "LC_ALL": "de_DE.UTF-8", "LANGUAGE": "de"}
        probe = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=self.elsewhere, env=env, capture_output=True, text=True)
        if "not a git repository" in probe.stderr:
            self.skipTest("git here prints English under de_DE, so this can't show the C-locale fix")
        r = self.hook(self.elsewhere, hook_input(self.elsewhere / ".env"), env=env)
        self.assertEqual(r.returncode, 0, r.stderr)


    def test_an_edit_in_a_linked_worktree_of_this_repo_is_checked(self):
        git(self.repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "one")
        wt = temp_root(self) / "wt"
        git(self.repo, "worktree", "add", "-q", str(wt))
        r = self.hook(self.elsewhere, hook_input(wt / "sub/.env"))
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("API_TOKEN", r.stderr)

    def test_json_that_is_not_a_hook_payload_gets_the_full_check(self):
        r = self.hook(self.repo, '{"anything": 1}')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("FAIL", r.stdout)

    def test_an_edit_in_another_repo_is_left_to_that_repo(self):
        other = temp_root(self)
        git(other, "init", "-q")
        (other / ".env").write_text("API_TOKEN=plain-value\n")
        git(other, "add", "-f", ".env")
        r = self.hook(self.elsewhere, hook_input(other / ".env"))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_input_that_is_not_utf8_is_refused(self):
        r = subprocess.run(
            [sys.executable, str(self.script)], cwd=self.elsewhere, env=ENV,
            capture_output=True, input=b'{"tool_input": {"file_path": "\xff"}}',
        )
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn(b"not UTF-8", r.stderr)


class DotenvForms(unittest.TestCase):
    """Lines dotenv reads as variables are checked, whatever form they take."""

    def setUp(self):
        self.root = temp_root(self)
        git(self.root, "init", "-q")

    def check(self, data: bytes):
        (self.root / ".env").write_bytes(data)
        git(self.root, "add", "-f", ".env")
        return run(self.root, "--staged")

    def test_a_byte_order_mark_does_not_hide_line_one(self):
        r = self.check(b"\xef\xbb\xbfAPI_TOKEN=plain-value\n")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("API_TOKEN", r.stderr)

    def test_colon_form_and_dotted_keys_are_checked(self):
        for line, key in ((b"API_TOKEN: plain-value\n", "API_TOKEN"), (b"api.token=plain-value\n", "api.token"), (b"API-TOKEN=plain-value\n", "API-TOKEN")):
            r = self.check(line)
            self.assertEqual(r.returncode, 1, (line, r.stderr))
            self.assertIn(key, r.stderr)

    def test_a_multi_line_value_is_one_value(self):
        # Lines inside the quotes are not keys; the value itself is plain text.
        r = self.check(b'NOTE="first line\nname: value\nlast"\nOTHER=\n')
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("NOTE", r.stderr)
        self.assertNotIn("name", r.stderr)

    def test_backtick_quotes_are_quotes(self):
        r = self.check(b'API_TOKEN=`encrypted:abc`\nTICK=``\n')
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_trailing_comment_is_read_as_part_of_the_value(self):
        # Its text is committed, so a secret could sit in it: reported, as before this PR.
        for line in (b'API_TOKEN="encrypted:abc" # sk_live_plain\n', b"API_TOKEN= # sk_live_plain\n"):
            r = self.check(line)
            self.assertEqual(r.returncode, 1, line)

    def test_nothing_hides_behind_an_unusual_line_break(self):
        # Read both ways: U+2028 inside a value, and U+2028 starting a "line" after a comment.
        for text in ("API_TOKEN=\u2028OTHER=plain\n", "# note\u2028OTHER=plain\n"):
            r = self.check(text.encode())
            self.assertEqual(r.returncode, 1, text)
            self.assertIn("OTHER", r.stderr)

    def test_a_public_key_for_another_environment_passes(self):
        r = self.check(b"DOTENV_PUBLIC_KEY_PRODUCTION=03abc\n")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_text_after_a_closing_quote_is_part_of_the_value(self):
        # dotenv reads the whole raw text, so a quoted blank or ciphertext with more after it
        # is not blank or ciphertext.
        for line in (b'API_TOKEN=""sk_live_plain\n', b'API_TOKEN="encrypted:abc"plain\n'):
            r = self.check(line)
            self.assertEqual(r.returncode, 1, line)
            self.assertIn("API_TOKEN", r.stderr)

    def test_nothing_hides_behind_a_bare_hash(self):
        r = self.check(b"API_TOKEN=#sk_live_plain\n")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("API_TOKEN", r.stderr)

    def test_a_value_on_the_line_after_its_key_is_reported(self):
        # dotenv reads `KEY=` then a quoted value on the next line as KEY's value.
        # (text, the line reported, a line that must not be reported: the blank key line is fine)
        cases = (
            (b"API_TOKEN=\n'plain-value'\n", ":2:", ":1:"),
            (b"API_TOKEN=\n\"plain-value\"\n", ":2:", ":1:"),
            (b"stray text\n", ":1:", None),
        )
        for text, reported, not_reported in cases:
            r = self.check(text)
            self.assertEqual(r.returncode, 1, text)
            self.assertIn(reported, r.stderr)
            self.assertIn("not KEY=value", r.stderr)
            if not_reported:
                self.assertNotIn(not_reported, r.stderr)

    def test_an_unclosed_quote_hides_nothing(self):
        # Even on a public key: an unclosed quote is reported, and when nothing closes it the
        # next lines are still read as keys.
        r = self.check(b'DOTENV_PUBLIC_KEY="abc\nAPI_TOKEN=plain-value\n')
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("DOTENV_PUBLIC_KEY", r.stderr)
        self.assertIn("API_TOKEN", r.stderr)

    def test_a_value_that_is_not_utf8_is_refused(self):
        r = self.check(b"API_TOKEN=caf\xe9\n")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("not UTF-8", r.stderr)

    def test_a_path_that_looks_like_a_stage_is_read(self):
        (self.root / "1:x").mkdir()
        (self.root / "1:x/.env").write_text("API_TOKEN=plain-value\n")
        git(self.root, "add", "-f", "1:x/.env")
        r = run(self.root, "--staged")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("API_TOKEN", r.stderr)

    def test_an_unreadable_tracked_file_fails_the_full_check(self):
        (self.root / ".env").write_text('API_TOKEN="encrypted:abc"\n')
        git(self.root, "add", "-f", ".env")
        (self.root / ".env").unlink()
        (self.root / ".env").mkdir()  # a folder where the tracked file was
        r = run(self.root, "--check")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("could not be read", r.stdout)


class NoArguments(unittest.TestCase):
    """The setup skills run the script with no arguments and nothing on stdin: a full check."""

    def setUp(self):
        self.root = temp_root(self)
        git(self.root, "init", "-q")

    def test_a_clean_repo_passes(self):
        (self.root / ".env").write_text('API_TOKEN="encrypted:abc"\n')
        git(self.root, "add", "-f", ".env")
        r = run(self.root, stdin="")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OK", r.stdout)

    def test_a_plain_text_value_fails(self):
        (self.root / ".env").write_text("API_TOKEN=plain-value\n")
        git(self.root, "add", "-f", ".env")
        r = run(self.root, stdin="")
        self.assertEqual(r.returncode, 1, r.stdout)


class GitCannotList(unittest.TestCase):
    """Outside a git repository git can't list files: the commit and full checks refuse."""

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


if __name__ == "__main__":
    unittest.main()
