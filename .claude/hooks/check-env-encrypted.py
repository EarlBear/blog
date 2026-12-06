#!/usr/bin/env python3
"""Guard the dotenvx invariant: no plaintext secret in a committed .env* file.

gitleaks catches *secret-shaped* values (AWS keys, PEM blocks, long tokens) but NOT a
plaintext config value that doesn't match a signature — e.g. `PUBLIC_SUPABASE_URL=https://…`
or a reworded var. This check enforces the STRUCTURAL rule instead: every value in a
git-tracked (or staged) `.env*` file must be either

  • dotenvx ciphertext            NAME="encrypted:BASE64…"
  • the dotenvx public key         DOTENV_PUBLIC_KEY="…"   (safe by design — it's public)
  • an empty placeholder           NAME=            (a template line, e.g. in .env.example)

Anything else is a plaintext value sitting in a committed file → fail. So is any line that is
not KEY=value, a comment or blank: dotenv reads `KEY=` with a quoted value on the next line as
that key's value, so such a line may hold one. The raw `.env` and
`.env.keys` are gitignored, so in practice this polices `.env.example` and anything a
`git add -f` tries to sneak in.

Modes (mirrors check-task-files.py):
  1. Hook mode (stdin = PostToolUse JSON): if the tool touched a .env* file, re-check the
     tracked/staged .env* set; exit 2 with an explanation on violation so it gets fixed.
  2. CLI mode (--check, a terminal, or nothing on stdin): check every tracked .env* file,
     exit 0 clean / 1 on a violation or when git can't list the files. Used by `make check`
     and by the setup skills, which run it with no arguments.
  Hook mode refuses (exit 2) input it can't read, and an edit whose repo git can't find.

Pre-commit usage: `python3 .claude/hooks/check-env-encrypted.py --staged` checks only the
files staged for commit (so it blocks the actual commit, not unrelated working-tree state).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

# A .env* file we police. Not .env.example's siblings only — any dotenv file.
ENV_GLOB_RE = re.compile(r"(^|/)\.env(\.[^/]+)?$")
# A KEY=VALUE line (dotenv). Captures the raw value (may be quoted).
# The forms dotenv reads: keys may hold '.' and '-', and `KEY: value` works like `KEY=value`.
KV_RE = re.compile(r'^\s*(?:export\s+)?([\w.-]+)(?:\s*=\s*|:\s+)(.*)$')
# Keys whose value is public by design (safe to store plaintext).
PUBLIC_KEYS = {"DOTENV_PUBLIC_KEY"}
# The command that runs the full check in this repo (named in the edit hook's error).
FULL_CHECK = "make secrets-check"


QUOTES = "\"'`"


def _unquote(v: str) -> str:
    """The value inside its quotes (" ' or `). Nothing may follow the closing quote, not even a
    comment: a comment's text is committed too, so it is read as part of the value and a secret
    can't hide in it. Unquoted values are taken whole for the same reason."""
    v = v.strip()
    if v and v[0] in QUOTES:
        end = v.find(v[0], 1)
        if end != -1 and not v[end + 1:].strip():
            return v[1:end]
    return v


def _is_ok_value(key: str, raw: str) -> bool:
    val = _unquote(raw)
    if val == "":
        return True  # empty placeholder — a template line
    if key in PUBLIC_KEYS or key.startswith("DOTENV_PUBLIC_KEY_"):  # dotenvx: one per environment
        return True  # dotenvx public key is meant to be public
    if val.startswith("encrypted:"):
        return True  # dotenvx ciphertext
    return False  # a plaintext value in a committed .env* → not allowed


# git in the C locale, so its "not a git repository" reads the same in every language.
GIT_ENV = {**os.environ, "LC_ALL": "C"}


def _git(cwd: Path, *args: str) -> bytes | None:
    """git's output, or None when git fails or can't run (the caller must refuse, not pass)."""
    try:
        return subprocess.run(
            ["git", *args], cwd=cwd, env=GIT_ENV, capture_output=True, check=True
        ).stdout
    except Exception:
        return None


def _env_paths(out: bytes) -> list[str]:
    # -z output: no quoting, so a path with non-ASCII characters is matched as it is.
    names = out.decode("utf-8", "surrogateescape").split("\0")
    return [p for p in names if p and ENV_GLOB_RE.search(p)]


def _tracked_env_files(root: Path) -> list[str] | None:
    """The tracked .env* files, or None when git can't list them (the caller must refuse)."""
    out = _git(root, "ls-files", "-z")
    return None if out is None else _env_paths(out)


def _staged_env_files(root: Path) -> list[str] | None:
    """The staged .env* files, or None when git can't list them (the caller must refuse).

    --no-renames: a file renamed into a .env* name shows as added, so it is checked too.
    """
    out = _git(
        root, "diff", "--cached", "--name-only", "-z", "--no-renames", "--diff-filter=ACMT"
    )
    return None if out is None else _env_paths(out)


def _problems(rel: str, data: bytes) -> list[str]:
    if b"\0" in data:
        # UTF-16 or binary: decoding it as UTF-8 leaves no line the checks can read.
        return [f"{rel}: not UTF-8 text (it has NUL bytes), so its values can't be checked — save it as UTF-8."]
    try:
        text = data.decode("utf-8-sig")  # -sig: a byte-order mark would hide line 1
    except UnicodeDecodeError:
        return [f"{rel}: not UTF-8 text, so its values can't be checked — save it as UTF-8."]
    # Read twice, and report what either reading finds. Split only at \r and \n, a value
    # could hide after U+2028 (dotenv's multi-line regex starts a line there); split at every
    # break str.splitlines() knows, one could hide on a "line" dotenv never sees.
    errs: list[str] = []
    for lines in (re.split(r"\r\n|\r|\n", text), text.splitlines()):
        errs += [e for e in _line_problems(rel, lines) if e not in errs]
    return errs


def _line_problems(rel: str, lines: list[str]) -> list[str]:
    errs: list[str] = []
    open_quote = ""  # inside a quoted value that runs over several lines
    for i, line in enumerate(lines, 1):
        if open_quote:
            if open_quote in line:
                open_quote = ""
            continue  # a line of the value, not a key
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = KV_RE.match(line)
        if not m:
            # Not a key line. dotenv can still read it as a value: `KEY=` followed by a quoted
            # value on the next line is KEY's value. Report it rather than skip it.
            errs.append(
                f"{rel}:{i}: a line that is not KEY=value, a comment or blank in a committed "
                f".env* — dotenv may read it as the value of the key above it. If it is a value, "
                f"put it on its key's line and run `make encrypt`; otherwise delete it or make it "
                f"a comment (#)."
            )
            continue
        key, raw = m.group(1), m.group(2)
        v = raw.strip()
        if v and v[0] in QUOTES and v.find(v[0], 1) == -1:
            # An unclosed quote: a value that runs over several lines (a PEM key) when a later
            # line closes it, else a broken line. Neither is ciphertext or blank, whatever the
            # key, so it is reported; the value's own lines are then not read as keys.
            if any(v[0] in later for later in lines[i:]):
                open_quote = v[0]
            ok = False
        else:
            ok = _is_ok_value(key, raw)
        if not ok:
            errs.append(
                f"{rel}:{i}: PLAINTEXT value for {key} in a committed .env* — "
                f"run `make encrypt` (or blank it if this is a template)."
            )
    return errs


def violations(root: Path, files: list[str]) -> list[str]:
    """Plaintext values in the working-tree copies of files (make check, the edit hook)."""
    errs: list[str] = []
    for rel in files:
        f = root / rel
        if not f.exists():
            continue  # tracked but deleted here: the deletion is what a commit would hold
        try:
            data = f.read_bytes()
        except OSError as e:
            errs.append(f"{rel}: could not be read ({e.strerror}), so it was not checked.")
            continue
        errs += _problems(rel, data)
    return errs


def staged_violations(root: Path, files: list[str]) -> tuple[list[str], list[str]]:
    """Plaintext values in the staged copies (what the commit holds), and the files git
    could not show (the caller must refuse)."""
    errs: list[str] = []
    unreadable: list[str] = []
    for rel in files:
        out = _git(root, "show", f":0:{rel}")
        if out is None:
            unreadable.append(rel)
            continue
        errs += _problems(rel, out)
    return errs, unreadable


NOT_A_REPO = "not a repo"
# The repo this script belongs to (.claude/hooks/ is two folders down): the only one whose .env*
# files it judges.
OWN_ROOT = Path(__file__).resolve().parents[2]


def _root(start: Path | None = None) -> Path | str | None:
    """The top of the git repo holding start (default: here); NOT_A_REPO when start is in no
    repo; None when git failed or refused the folder (missing, dubious ownership, inside .git):
    the caller must refuse."""
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=start or Path.cwd(), env=GIT_ENV, capture_output=True,
        )
    except Exception:
        return None
    if r.returncode == 0:
        return Path(r.stdout.decode("utf-8", "surrogateescape").strip())
    if b"not a git repository" in r.stderr:
        return NOT_A_REPO
    return None


def _same_repo(root: Path) -> bool | None:
    """Whether root is a checkout of this script's own repo (any worktree of it); None when git
    can't say (the caller must refuse)."""
    # No --path-format=absolute (git 2.31+): the answer may be relative to the folder asked.
    dirs = [_git(p, "rev-parse", "--git-common-dir") for p in (root, OWN_ROOT)]
    if None in dirs:
        return None
    a, b = (p / d.decode("utf-8", "surrogateescape").strip() for p, d in zip((root, OWN_ROOT), dirs))
    try:
        return os.path.samefile(a, b)
    except OSError:
        return None


def _full_check() -> int:
    """Check every tracked .env* file (make check, and a run with nothing on stdin)."""
    root = _root()
    files = _tracked_env_files(root) if isinstance(root, Path) else None
    if files is None:
        print("check-env-encrypted: FAIL — git could not list the tracked files, so nothing was checked")
        return 1
    errs = violations(root, files)
    if errs:
        print("check-env-encrypted: FAIL")
        print("\n".join("  " + e for e in errs))
        return 1
    n = len(files)
    print(f"check-env-encrypted: OK ({n} tracked .env* file{'s' if n != 1 else ''}, all encrypted/blank)")
    return 0


def _refuse_hook(why: str) -> int:
    sys.stderr.write(
        f"check-env-encrypted: {why}, so nothing was checked. Run it with --check to check the "
        "tracked files.\n"
    )
    return 2


def main() -> int:
    args = set(sys.argv[1:])

    # --staged: only the files staged for this commit (pre-commit hook), read as staged.
    if "--staged" in args:
        root = _root()
        files = _staged_env_files(root) if isinstance(root, Path) else None
        if files is None:
            sys.stderr.write(
                "check-env-encrypted: git could not list the staged files, so nothing was "
                "checked — commit blocked. Run `git status` to see what git says, fix it, and "
                "commit again.\n"
            )
            return 1
        errs, unreadable = staged_violations(root, files)
        if unreadable:
            sys.stderr.write(
                "check-env-encrypted: git could not show the staged copy of "
                + ", ".join(unreadable)
                + ", so it was not checked — commit blocked.\n"
            )
            return 1
        if errs:
            sys.stderr.write("Plaintext secret in a staged .env* file — commit blocked:\n")
            sys.stderr.write("\n".join("  " + e for e in errs) + "\n")
            return 1
        return 0

    # --check / CLI: the whole tracked set (make check).
    if "--check" in args or sys.stdin.isatty():
        return _full_check()

    # Nothing on stdin (a script or skill running it with no arguments): the full check.
    try:
        raw = sys.stdin.buffer.read().decode("utf-8")
    except UnicodeDecodeError:
        return _refuse_hook("the input on stdin is not UTF-8 text")
    if not raw.strip():
        return _full_check()

    # Hook mode: PostToolUse JSON on stdin. Only act if a .env* was touched.
    try:
        payload = json.loads(raw)
    except Exception:
        return _refuse_hook("expected a tool-use JSON on stdin and could not read one")
    if not isinstance(payload, dict):
        return _refuse_hook("the tool-use JSON on stdin is not an object")
    if "hook_event_name" not in payload and "tool_name" not in payload:
        return _full_check()  # not a hook's payload: a script piping something in
    tool_input = payload.get("tool_input")
    if tool_input is None:
        tool_input = {}
    if not isinstance(tool_input, dict):
        return _refuse_hook("the tool-use JSON's tool_input is not an object")
    touched = str(tool_input.get("file_path", "") or "").replace("\\", "/")
    if not ENV_GLOB_RE.search(touched):
        return 0
    # Check the repo the edited file is in, not the folder the session started in.
    session_dir = Path(str(payload.get("cwd") or Path.cwd()))
    edited = Path(touched)
    if not edited.is_absolute():
        edited = session_dir / edited
    root = _root(edited.parent if edited.parent.is_dir() else session_dir)
    if root == NOT_A_REPO:
        return 0  # the edited file is in no git repo, so nothing here can be committed
    if root is None:
        return _refuse_hook("git failed or refused the folder while finding the edited file's repo")
    same = _same_repo(root)
    if same is None:
        return _refuse_hook("git could not tell whether the edited file is in this repo")
    if not same:
        return 0  # another repo's .env* file: that repo's own rules apply, not this one's
    files = _tracked_env_files(root)
    if files is None:
        sys.stderr.write(
            f"check-env-encrypted: git could not list the tracked files in {root}, so the .env* "
            f"files were not checked. Run `{FULL_CHECK}` once git works again.\n"
        )
        return 2
    errs = violations(root, files)
    if errs:
        sys.stderr.write(
            "A committed .env* file has a PLAINTEXT value. dotenvx keeps values as "
            "`encrypted:` ciphertext; template files keep them blank.\n"
        )
        sys.stderr.write("\n".join("  " + e for e in errs) + "\n")
        sys.stderr.write("Fix: `make encrypt` (real values) or blank the placeholder.\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
