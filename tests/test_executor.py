from __future__ import annotations

import json
import os
import signal
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

# unittest discover -s tests imports modules as top-level names, so the
# package __init__ is not guaranteed to run. Keep the no-PYTHONPATH contract.
_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from opencode_delegate import executor
from opencode_delegate.parser import parse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]
FAKE = Path(__file__).resolve().parent / "fake_opencode.py"


def make_executable(path: Path) -> None:
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class ExecutorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        make_executable(FAKE)

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.state = self.root / "state"
        self.counter = self.root / "counter"
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "OPENCODE_DELEGATE_BIN": str(FAKE),
                "OPENCODE_DELEGATE_STATE": str(self.state),
                "OPENCODE_DELEGATE_MODEL": "test/model",
                "OPENCODE_DELEGATE_DEPTH": "0",
                "FAKE_OC_COUNTER": str(self.counter),
                "FAKE_OC_MODE": "ok",
                "FAKE_OC_TOUCH": str(self.repo / "forbidden.txt"),
            },
            clear=False,
        )
        self.env_patch.start()

    def tearDown(self) -> None:
        self.env_patch.stop()
        self.temp.cleanup()

    def run_delegate(self, **kwargs):
        kwargs.setdefault("cwd", self.repo)
        kwargs.setdefault("state_dir", self.state)
        kwargs.setdefault("timeout", 20)
        return executor.run_task("do the thing", **kwargs)

    def test_ok_run_returns_artifact_and_usage(self) -> None:
        result = self.run_delegate()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["exit"], 0)
        self.assertEqual(result["model"], "test/model")
        self.assertEqual(result["tokens"]["input"], 12)
        self.assertEqual(result["tokens"]["output"], 34)
        self.assertEqual(result["tokens"]["cached"], 5)
        self.assertAlmostEqual(result["cost"], 0.001234)
        artifact = Path(result["result_path"]).read_text(encoding="utf-8")
        self.assertIn("FAKE_OK: do the thing", artifact)
        self.assertFalse(result["truncated"])
        self.assertEqual(result["attempts"], 1)

    def test_empty_stream_retries_once_then_succeeds(self) -> None:
        os.environ["FAKE_OC_MODE"] = "empty_then_ok"
        result = self.run_delegate(max_empty_retries=1)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(self.counter.read_text(encoding="utf-8").strip(), "2")
        artifact = Path(result["result_path"]).read_text(encoding="utf-8")
        self.assertIn("FAKE_OK_AFTER_RETRY", artifact)

    def test_empty_stream_retry_cap_is_enforced(self) -> None:
        os.environ["FAKE_OC_MODE"] = "always_empty"
        result = self.run_delegate(max_empty_retries=1)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["exit"], 1)
        self.assertEqual(result["attempts"], 2)
        self.assertFalse(self.counter.exists())

    def test_truncation_preserves_full_artifact(self) -> None:
        os.environ["FAKE_OC_MODE"] = "huge"
        result = self.run_delegate(max_artifact_chars=1000)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["truncated"])
        self.assertIsNotNone(result["result_full_path"])
        result_text = Path(result["result_path"]).read_text(encoding="utf-8")
        full_text = Path(result["result_full_path"]).read_text(encoding="utf-8")
        self.assertIn("result.full.md", result_text)
        self.assertGreater(len(full_text), 30000)
        self.assertLessEqual(len(result_text), 1000)
        self.assertTrue(result_text.startswith("HUGE-"))
        self.assertIn("HUGE-", full_text)

    def test_head_tail_clipping_keeps_final_summary(self) -> None:
        job_dir = self.root / "clip-job"
        body = "HEAD-" + ("x" * 5000) + "-TAIL"
        result = executor.build_artifact("clip-job", body, 500, job_dir)
        self.assertTrue(result["truncated"])
        artifact = Path(result["result_path"]).read_text(encoding="utf-8")
        full = Path(result["result_full_path"]).read_text(encoding="utf-8")
        self.assertTrue(artifact.startswith("HEAD-"))
        self.assertTrue(artifact.rstrip().endswith("-TAIL"))
        self.assertIn("omitted", artifact)
        self.assertIn("result.full.md", artifact)
        self.assertEqual(full, body)
        self.assertLessEqual(len(artifact), 500)

    def test_compact_artifact_keeps_only_final_step(self) -> None:
        os.environ["FAKE_OC_MODE"] = "multi_step"
        result = self.run_delegate()
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["truncated"])
        compact = Path(result["result_path"]).read_text(encoding="utf-8")
        full = Path(result["result_full_path"]).read_text(encoding="utf-8")
        self.assertIn("FINAL SUMMARY", compact)
        self.assertNotIn("FIRST STEP DETAIL", compact)
        self.assertIn("result.full.md", compact)
        self.assertIn("FIRST STEP DETAIL", full)
        self.assertIn("FINAL SUMMARY", full)

    def test_sigterm_finalizes_partial_telemetry(self) -> None:
        job_id = executor.new_job_id()

        def fake_run(command, cwd, env, stream_path, stderr_path, timeout, job, job_dir):
            events = [
                {
                    "type": "message.part.updated",
                    "properties": {
                        "part": {"id": "p", "type": "text", "text": "partial answer"}
                    },
                },
                {
                    "type": "step_finish",
                    "part": {
                        "id": "s",
                        "type": "step-finish",
                        "tokens": {
                            "input": 9,
                            "output": 4,
                            "reasoning": 2,
                            "cache": {"read": 1},
                        },
                        "cost": 0.7,
                    },
                },
            ]
            stream_path.write_text(
                "".join(json.dumps(event) + "\n" for event in events),
                encoding="utf-8",
            )
            os.kill(os.getpid(), signal.SIGTERM)
            return 0, False

        with mock.patch.object(
            executor, "_run_openode_process", side_effect=fake_run
        ):
            result = self.run_delegate(job_id=job_id)

        self.assertNotEqual(result["status"], "running")
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["exit"], 130)
        self.assertEqual(result["tokens"]["input"], 9)
        self.assertEqual(result["tokens"]["output"], 4)
        self.assertEqual(result["tokens"]["cached"], 1)
        self.assertEqual(result["tokens"]["reasoning"], 2)
        self.assertAlmostEqual(result["cost"], 0.7)
        self.assertTrue(Path(result["result_path"]).is_file())
        self.assertIn(
            "partial answer",
            Path(result["result_path"]).read_text(encoding="utf-8"),
        )
        stored = executor.get_job(job_id, self.state)
        self.assertEqual(stored["status"], "cancelled")
        ledger = (self.state / "ledger.jsonl").read_text(encoding="utf-8")
        records = [json.loads(line) for line in ledger.splitlines() if line]
        self.assertEqual(records[-1]["job"], job_id)
        self.assertEqual(records[-1]["tokens"]["input"], 9)

    def test_full_stream_telemetry_flows_to_job_and_ledger(self) -> None:
        os.environ["FAKE_OC_MODE"] = "telemetry"
        result = self.run_delegate()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["tokens"]["reasoning"], 3)
        self.assertEqual(result["steps"], 1)
        self.assertEqual(result["tool_calls"], 1)
        stored = executor.get_job(result["job"], self.state)
        self.assertEqual(stored["tokens"]["reasoning"], 3)
        self.assertEqual(stored["steps"], 1)
        self.assertEqual(stored["tool_calls"], 1)
        records = [
            json.loads(line)
            for line in (self.state / "ledger.jsonl").read_text(
                encoding="utf-8"
            ).splitlines()
            if line
        ]
        self.assertEqual(records[-1]["steps"], 1)
        self.assertEqual(records[-1]["tool_calls"], 1)
        self.assertEqual(records[-1]["tokens"]["reasoning"], 3)

    def test_full_artifact_is_never_overwritten(self) -> None:
        job_dir = self.root / "artifact-job"
        original = "A" * 2500
        first = executor.build_artifact("artifact-job", original, 100, job_dir)
        self.assertTrue(first["truncated"])
        full = Path(first["result_full_path"])
        before = full.read_text(encoding="utf-8")
        second = executor.build_artifact("artifact-job", "B" * 50, 100, job_dir)
        self.assertFalse(second["truncated"])
        self.assertEqual(full.read_text(encoding="utf-8"), before)
        self.assertEqual(before, original)

    def test_worker_failure_preserves_exit_and_stderr(self) -> None:
        os.environ["FAKE_OC_MODE"] = "fail"
        result = self.run_delegate()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["exit"], 7)
        self.assertIn("fake worker failure", result["message"])

    def test_timeout_terminates_process_group(self) -> None:
        os.environ["FAKE_OC_MODE"] = "timeout"
        started = time.monotonic()
        result = self.run_delegate(timeout=0.4)
        elapsed = time.monotonic() - started
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(result["exit"], 124)
        self.assertLess(elapsed, 10)

    def test_cancel_race_preserves_cancelled_status(self) -> None:
        os.environ["FAKE_OC_MODE"] = "slow_ok"
        os.environ["FAKE_OC_SLEEP"] = "15"
        job_id = executor.new_job_id()
        outcome: dict = {}
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                outcome.update(
                    self.run_delegate(job_id=job_id, timeout=30)
                )
            except BaseException as exc:  # pragma: no cover - diagnostic
                errors.append(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        job_dir = executor.job_directory(job_id, self.state)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            runtime = job_dir / "runtime.json"
            if runtime.is_file():
                try:
                    data = json.loads(runtime.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    data = {}
                if data.get("pid"):
                    break
            time.sleep(0.05)

        cancelled = executor.cancel_job(job_id, state_dir=self.state)
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive(), "worker did not stop after cancel")
        self.assertFalse(errors, f"worker crashed: {errors}")
        self.assertIsNotNone(cancelled)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(executor.get_job(job_id, self.state)["status"], "cancelled")
        self.assertEqual(outcome["status"], "cancelled")

    def test_recursion_guard_blocks_nested_delegation(self) -> None:
        os.environ["OPENCODE_DELEGATE_DEPTH"] = "1"
        result = self.run_delegate()
        self.assertEqual(result["status"], "recursion_blocked")
        self.assertEqual(result["exit"], 4)
        self.assertIn("refus", result["message"])

    def test_background_worker_completes(self) -> None:
        job = self.run_delegate(background=True)
        self.assertEqual(job["status"], "running")
        job_id = job["job"]
        job_path = executor.job_directory(job_id, self.state) / "job.json"
        deadline = time.monotonic() + 15
        final: dict = {}
        while time.monotonic() < deadline:
            try:
                final = json.loads(job_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                final = {}
            if final.get("status") not in {"pending", "running"}:
                break
            time.sleep(0.05)
        self.assertEqual(final.get("status"), "ok", final)
        self.assertEqual(final["exit"], 0)
        self.assertIsNotNone(final["result_path"])

    def test_parser_reads_fake_stream(self) -> None:
        stream = self.root / "stream.jsonl"
        stream.write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "type": "message.part.updated",
                            "properties": {
                                "part": {"id": "p", "type": "text", "text": "hello"}
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "type": "message.part.updated",
                            "properties": {
                                "part": {
                                    "id": "p",
                                    "type": "text",
                                    "text": "hello world",
                                }
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "type": "step_finish",
                            "part": {
                                "id": "s",
                                "tokens": {
                                    "input": 2,
                                    "output": 3,
                                    "cache": {"read": 1},
                                },
                                "cost": 0.5,
                            },
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        parsed = parse_stream(stream)
        self.assertEqual(parsed["text"], "hello world")
        self.assertEqual(
            parsed["tokens"],
            {"input": 2, "output": 3, "cached": 1, "reasoning": 0},
        )
        self.assertEqual(parsed["cost"], 0.5)
        self.assertEqual(parsed["steps"], 1)
        self.assertEqual(parsed["tool_calls"], 0)
        self.assertGreater(parsed["stream_bytes"], 0)

    def test_parser_handles_real_text_and_step_finish_shape(self) -> None:
        stream = self.root / "real-shape.jsonl"
        events = [
            {
                "type": "text",
                "part": {
                    "id": "part-1",
                    "messageID": "msg-1",
                    "type": "text",
                    "text": "assistant answer",
                },
            },
            {
                "type": "step_finish",
                "part": {
                    "id": "step-1",
                    "messageID": "msg-1",
                    "type": "step-finish",
                    "tokens": {"input": 10, "output": 20, "cache": {"read": 2}},
                    "cost": 0.25,
                },
            },
            {
                "type": "step_finish",
                "part": {
                    "id": "step-2",
                    "messageID": "msg-1",
                    "type": "step-finish",
                    "tokens": {"input": 1, "output": 2, "cache": {"read": 3}},
                    "cost": 0.5,
                },
            },
        ]
        stream.write_text(
            "".join(json.dumps(event) + "\n" for event in events),
            encoding="utf-8",
        )
        parsed = parse_stream(stream)
        self.assertEqual(parsed["text"], "assistant answer")
        self.assertEqual(
            parsed["tokens"],
            {"input": 11, "output": 22, "cached": 5, "reasoning": 0},
        )
        self.assertEqual(parsed["cost"], 0.75)
        self.assertEqual(parsed["steps"], 2)

    def test_parser_tolerates_bad_input(self) -> None:
        self.assertEqual(
            parse_stream(self.root / "missing.jsonl")["text"], ""
        )
        bad = self.root / "bad.jsonl"
        bad.write_text("not json\n{\n", encoding="utf-8")
        parsed = parse_stream(bad)
        self.assertIn("not json", parsed["text"])


if __name__ == "__main__":
    unittest.main()
