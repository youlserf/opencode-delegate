"""Repository scope checks and optional worktree isolation.

Scope is a post-condition, not a prompt instruction.  The executor snapshots
dirty files before the worker starts, then compares the resulting change set
against allow and deny globs.  A violation is a hard failure (exit 5).

Glob rules
----------
* ``*`` matches any characters except ``/``.
* ``?`` matches one character except ``/``.
* ``**`` matches across ``/`` boundaries, including zero directories.
* A pattern with no ``/`` is matched against the basename at any depth.
* A leading ``/`` anchors the pattern at the repository root.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Iterable

__all__ = [
    "changed_files",
    "check_scope",
    "cleanup_worktree",
    "create_worktree",
    "diff_summary",
    "glob_match",
]

_GIT_TIMEOUT = 60


def _git(args: list[str], cwd: str | os.PathLike[str], timeout: float = _GIT_TIMEOUT) -> bytes:
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return b""
    return completed.stdout if completed.returncode == 0 else b""


def _git_text(args: list[str], cwd: str | os.PathLike[str]) -> str:
    return _git(args, cwd).decode("utf-8", errors="replace").strip()


def _normalise(path: str) -> str:
    value = path.replace("\\", "/").strip()
    while value.startswith("./"):
        value = value[2:]
    return value.lstrip("/")


def _split_z(payload: bytes) -> list[str]:
    return [
        chunk.decode("utf-8", errors="replace")
        for chunk in payload.split(b"\0")
        if chunk
    ]


def changed_files(cwd: str | os.PathLike[str]) -> list[str]:
    """Return the working tree change set, including untracked files."""
    cwd = Path(cwd)
    found: set[str] = set()

    porcelain = _git(
        ["status", "--porcelain=v1", "-z", "--untracked-files=all"], cwd
    )
    entries = porcelain.split(b"\0")
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if len(entry) < 4:
            continue
        status = entry[:2].decode("utf-8", errors="replace")
        path = entry[3:].decode("utf-8", errors="replace")
        found.add(_normalise(path))
        if ("R" in status or "C" in status) and index < len(entries):
            # Rename/copy entries carry the source path in the next chunk.
            _normalise(entries[index].decode("utf-8", errors="replace"))
            index += 1

    for diff_args in (
        ["diff", "--name-only", "-z"],
        ["diff", "--cached", "--name-only", "-z"],
    ):
        for path in _split_z(_git(diff_args, cwd)):
            found.add(_normalise(path))

    return sorted(path for path in found if path)


def diff_summary(cwd: str | os.PathLike[str]) -> dict[str, int]:
    """Return compact ``git diff --numstat`` totals, zero outside git.

    Both unstaged and staged changes are included so the count matches the
    working tree relative to ``HEAD``.  Untracked files carry no diff lines and
    therefore contribute nothing here; :func:`changed_files` still sees them.
    """
    files: set[str] = set()
    insertions = 0
    deletions = 0
    for args in (["diff", "--numstat"], ["diff", "--cached", "--numstat"]):
        payload = _git(args, cwd).decode("utf-8", errors="replace")
        for line in payload.splitlines():
            columns = line.split("\t")
            if len(columns) < 3:
                continue
            added, removed, path = columns[0], columns[1], columns[2]
            files.add(_normalise(path))
            if added.isdigit():
                insertions += int(added)
            if removed.isdigit():
                deletions += int(removed)
    return {
        "files_changed": len(files),
        "insertions": insertions,
        "deletions": deletions,
    }


def _pattern_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    patterns: list[str] = []
    for item in value:
        patterns.extend(_pattern_list(item))
    return patterns


def _compile_glob(pattern: str) -> re.Pattern[str]:
    pattern = pattern.replace("\\", "/").strip()
    anchored = pattern.startswith("/")
    if anchored:
        pattern = pattern[1:]
    has_slash = "/" in pattern

    out: list[str] = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "*":
            if index + 1 < len(pattern) and pattern[index + 1] == "*":
                index += 2
                if index < len(pattern) and pattern[index] == "/":
                    out.append("(?:.*/)?")
                    index += 1
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "[":
            close = pattern.find("]", index + 1)
            if close == -1:
                out.append(re.escape(char))
            else:
                body = pattern[index + 1 : close]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[" + body + "]")
                index = close
        else:
            out.append(re.escape(char))
        index += 1

    prefix = "^" if (anchored or has_slash) else "^(?:.*/)?"
    return re.compile(prefix + "".join(out) + "$")


def glob_match(path: str, pattern: str) -> bool:
    """Match a repository-relative POSIX path against a glob pattern."""
    return bool(_compile_glob(pattern).match(_normalise(path)))


def _matches_any(path: str, patterns: Iterable[str]) -> bool:
    return any(glob_match(path, pattern) for pattern in patterns)


def check_scope(
    cwd: str | os.PathLike[str],
    allow_paths: Any = None,
    deny_paths: Any = None,
    pre_dirty_files: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Check the change set against allow/deny globs.

    Files already dirty before the worker started are excluded.  Deny rules
    always win.  When ``allow_paths`` is non-empty every changed file must match
    at least one allow rule.
    """
    allow = _pattern_list(allow_paths)
    deny = _pattern_list(deny_paths)
    baseline = {_normalise(path) for path in (pre_dirty_files or [])}

    changed = [path for path in changed_files(cwd) if path not in baseline]
    violations: list[str] = []
    for path in changed:
        denied = _matches_any(path, deny)
        outside_allow = bool(allow) and not _matches_any(path, allow)
        if denied or outside_allow:
            violations.append(path)

    return {
        "ok": not violations,
        "changed_files": changed,
        "violations": violations,
    }


def _safe_job_id(job_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", job_id).strip("-")
    return cleaned[:64] or "job"


def create_worktree(cwd: str | os.PathLike[str], job_id: str) -> dict[str, str]:
    """Create a detached git worktree outside the repository.

    Returns a dictionary with ``path``, ``repo``, ``base``, and ``job`` so the
    caller can clean it up without guessing the temporary root.
    """
    cwd = Path(cwd)
    repo = _git_text(["rev-parse", "--show-toplevel"], cwd)
    if not repo:
        raise RuntimeError(f"not a git repository: {cwd}")

    base = Path(tempfile.mkdtemp(prefix=f"oc-delegate-{_safe_job_id(job_id)}-"))
    path = base / "worktree"
    completed = subprocess.run(
        ["git", "worktree", "add", "--detach", str(path), "HEAD"],
        cwd=repo,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=_GIT_TIMEOUT,
        check=False,
    )
    if completed.returncode != 0:
        shutil.rmtree(base, ignore_errors=True)
        detail = (completed.stderr or "").strip()
        raise RuntimeError(f"git worktree add failed: {detail}")

    return {"path": str(path), "repo": repo, "base": str(base), "job": job_id}


def cleanup_worktree(
    cwd: str | os.PathLike[str], worktree: str | os.PathLike[str] | dict[str, str]
) -> bool:
    """Remove a worktree created by :func:`create_worktree`."""
    if isinstance(worktree, dict):
        target = Path(worktree["path"])
        repo = worktree.get("repo") or _git_text(
            ["rev-parse", "--show-toplevel"], cwd
        )
        base = worktree.get("base")
    else:
        target = Path(worktree)
        repo = _git_text(["rev-parse", "--show-toplevel"], cwd)
        base = None

    subprocess.run(
        ["git", "worktree", "remove", "--force", str(target)],
        cwd=repo or str(cwd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=_GIT_TIMEOUT,
        check=False,
    )
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)

    if base is None:
        parent = target.parent
        if parent.name.startswith("oc-delegate-"):
            base = str(parent)
    if base:
        shutil.rmtree(base, ignore_errors=True)

    return not target.exists()
