from __future__ import annotations

import os
import subprocess
import tempfile
import sys
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from opencode_delegate import executor
from opencode_delegate.scope import (
    changed_files,
    check_scope,
    cleanup_worktree,
    create_worktree,
    diff_summary,
    glob_match,
)

FAKE = Path(__file__).resolve().parent / "fake_opencode.py"


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )


class ScopeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.name", "Test User")
        git(self.repo, "config", "user.email", "test@example.invalid")
        (self.repo / "README.md").write_text("# repo\n", encoding="utf-8")
        git(self.repo, "add", "README.md")
        git(self.repo, "commit", "-qm", "initial")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_allow_paths_pass(self) -> None:
        (self.repo / "src").mkdir()
        (self.repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        result = check_scope(self.repo, allow_paths=["src/**"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["violations"], [])
        self.assertIn("src/a.py", result["changed_files"])

    def test_deny_paths_violation(self) -> None:
        (self.repo / "secrets.env").write_text("TOKEN=x\n", encoding="utf-8")
        result = check_scope(self.repo, deny_paths=["**/*.env"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["violations"], ["secrets.env"])

    def test_outside_allow_paths_is_violation(self) -> None:
        (self.repo / "notes.md").write_text("n\n", encoding="utf-8")
        result = check_scope(self.repo, allow_paths=["src/**"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["violations"], ["notes.md"])

    def test_pre_dirty_files_are_excluded(self) -> None:
        dirty = self.repo / "dirty.txt"
        dirty.write_text("before\n", encoding="utf-8")
        baseline = changed_files(self.repo)
        (self.repo / "new.txt").write_text("after\n", encoding="utf-8")
        result = check_scope(
            self.repo, allow_paths=["new.txt"], pre_dirty_files=baseline
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["changed_files"], ["new.txt"])

    def test_diff_summary_counts_changes(self) -> None:
        self.assertEqual(
            diff_summary(self.repo),
            {"files_changed": 0, "insertions": 0, "deletions": 0},
        )
        (self.repo / "README.md").write_text("# repo\nmore\n", encoding="utf-8")
        self.assertEqual(
            diff_summary(self.repo),
            {"files_changed": 1, "insertions": 1, "deletions": 0},
        )
        outside = self.root / "not-a-repo"
        outside.mkdir()
        self.assertEqual(
            diff_summary(outside),
            {"files_changed": 0, "insertions": 0, "deletions": 0},
        )

    def test_glob_semantics(self) -> None:
        self.assertTrue(glob_match("src/a.py", "src/*.py"))
        self.assertFalse(glob_match("src/deep/a.py", "src/*.py"))
        self.assertTrue(glob_match("src/deep/a.py", "src/**"))
        self.assertTrue(glob_match("deep/path/x.env", "**/*.env"))
        self.assertTrue(glob_match("x.env", "**/*.env"))
        self.assertTrue(glob_match("a/b/c.md", "c.md"))

    def test_worktree_create_and_cleanup(self) -> None:
        info = create_worktree(self.repo, "job-123")
        path = Path(info["path"])
        self.assertTrue(path.is_dir())
        self.assertTrue((path / "README.md").is_file())
        (path / "scratch.txt").write_text("work\n", encoding="utf-8")
        self.assertTrue(cleanup_worktree(self.repo, info))
        self.assertFalse(path.exists())
        self.assertFalse(Path(info["base"]).exists())
        listing = git(self.repo, "worktree", "list", "--porcelain").stdout
        self.assertNotIn(str(path), listing)

    def test_executor_scope_violation_exits_five(self) -> None:
        make_executable(FAKE)
        state = self.root / "state"
        env = {
            "OPENCODE_DELEGATE_BIN": str(FAKE),
            "OPENCODE_DELEGATE_STATE": str(state),
            "OPENCODE_DELEGATE_DEPTH": "0",
            "FAKE_OC_MODE": "touch_forbidden",
            "FAKE_OC_TOUCH": str(self.repo / "secret.env"),
        }
        with mock.patch.dict(os.environ, env, clear=False):
            result = executor.run_task(
                "touch a forbidden file",
                cwd=self.repo,
                state_dir=state,
                allow_paths=["allowed/**"],
                timeout=20,
            )
        self.assertEqual(result["status"], "scope_violation")
        self.assertEqual(result["exit"], 5)
        self.assertFalse(result["scope"]["ok"])
        self.assertIn("secret.env", result["scope"]["violations"])


def make_executable(path: Path) -> None:
    path.chmod(path.stat().st_mode | 0o111)


if __name__ == "__main__":
    unittest.main()
