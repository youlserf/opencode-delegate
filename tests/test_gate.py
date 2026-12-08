from __future__ import annotations

import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from opencode_delegate import executor
from opencode_delegate.gate import MAX_LOG_CHARS, run_gate

FAKE = Path(__file__).resolve().parent / "fake_opencode.py"


class GateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.log = self.root / "gate.log"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_pass(self) -> None:
        result = run_gate("true", self.root, self.log, timeout=10)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["log_path"], str(self.log))
        self.assertTrue(self.log.is_file())

    def test_compound_shell_gate(self) -> None:
        result = run_gate("true && true", self.root, self.log, timeout=10)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["exit_code"], 0)

    def test_failure_is_fail_and_log_is_captured(self) -> None:
        result = run_gate("echo boom && exit 7", self.root, self.log, timeout=10)
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["exit_code"], 7)
        self.assertIn("boom", self.log.read_text(encoding="utf-8"))

    def test_timeout_is_error(self) -> None:
        started = time.monotonic()
        result = run_gate("sleep 5", self.root, self.log, timeout=0.3)
        elapsed = time.monotonic() - started
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["exit_code"], 124)
        self.assertLess(elapsed, 4)
        self.assertTrue(self.log.is_file())

    def test_log_is_bounded(self) -> None:
        code = "print('x' * 20000)"
        result = run_gate(
            f"{sys.executable} -c {code!r}", self.root, self.log, timeout=10
        )
        self.assertEqual(result["status"], "pass")
        text = self.log.read_text(encoding="utf-8")
        self.assertLessEqual(len(text), MAX_LOG_CHARS)

    def test_skipped_without_command_or_auto_gate(self) -> None:
        result = run_gate("", self.root, self.log, timeout=10)
        self.assertEqual(result["status"], "skipped")
        self.assertIsNone(result["exit_code"])

    def test_auto_detects_repository_agentctl(self) -> None:
        binary = self.root / "bin" / "agentctl"
        binary.parent.mkdir()
        binary.write_text("#!/bin/sh\n echo auto-gate-ok\nexit 0\n", encoding="utf-8")
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
        result = run_gate("", self.root, self.log, timeout=10)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["exit_code"], 0)
        self.assertIn("auto-gate-ok", self.log.read_text(encoding="utf-8"))

    def test_no_auto_disables_detection(self) -> None:
        binary = self.root / "bin" / "agentctl"
        binary.parent.mkdir()
        binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
        result = run_gate("", self.root, self.log, timeout=10, auto_detect=False)
        self.assertEqual(result["status"], "skipped")


class GateEnforcementTest(unittest.TestCase):
    def setUp(self) -> None:
        mode = FAKE.stat().st_mode
        FAKE.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.state = self.root / "state"
        self.env = mock.patch.dict(
            os.environ,
            {
                "OPENCODE_DELEGATE_BIN": str(FAKE),
                "OPENCODE_DELEGATE_STATE": str(self.state),
                "OPENCODE_DELEGATE_DEPTH": "0",
                "FAKE_OC_MODE": "ok",
            },
            clear=False,
        )
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        self.temp.cleanup()

    def test_gate_failure_is_gate_failed_exit_three(self) -> None:
        result = executor.run_task(
            "work then fail the gate",
            cwd=self.repo,
            state_dir=self.state,
            gate="echo gate-broke && exit 9",
            timeout=20,
        )
        self.assertEqual(result["status"], "gate_failed")
        self.assertEqual(result["exit"], 3)
        self.assertEqual(result["gate"]["status"], "fail")
        self.assertEqual(result["gate"]["exit_code"], 9)
        gate_log = Path(result["gate"]["log_path"])
        self.assertTrue(gate_log.is_file())
        self.assertIn("gate-broke", gate_log.read_text(encoding="utf-8"))

    def test_gate_pass_keeps_ok(self) -> None:
        result = executor.run_task(
            "work then pass the gate",
            cwd=self.repo,
            state_dir=self.state,
            gate="true && true",
            timeout=20,
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["exit"], 0)
        self.assertEqual(result["gate"]["status"], "pass")


if __name__ == "__main__":
    unittest.main()
