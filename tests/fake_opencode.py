#!/usr/bin/env python3
"""Executable OpenCode stub used by the test suite.

Mode is selected by ``FAKE_OC_MODE``:

``ok``              one assistant message and usage numbers
``empty_then_ok``   first invocation is empty, later invocations succeed
``always_empty``    successful process with no assistant text
``huge``            30,000+ characters of assistant text
``timeout``         sleeps long enough for the executor to kill the group
``fail``            writes to stderr and exits 7
``touch_forbidden`` creates a file, then succeeds
``slow_ok``         sleeps ``FAKE_OC_SLEEP`` seconds, then succeeds
``telemetry``       emits a tool call, steps, reasoning tokens, and cost
``multi_step``      emits several assistant steps and a final summary
``models_missing``  ``models`` lists a different id than the requested model
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path


def emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def task_from_argv(argv: list[str]) -> str:
    if "run" in argv:
        index = argv.index("run")
        if index + 1 < len(argv):
            return argv[index + 1]
    return argv[-1] if argv else ""


def counter_path() -> Path:
    configured = os.environ.get("FAKE_OC_COUNTER")
    if configured:
        return Path(configured)
    state = os.environ.get("OPENCODE_DELEGATE_STATE")
    if state:
        return Path(state) / "fake_counter"
    return Path(".fake_oc_counter")


def bump_counter() -> int:
    path = counter_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        value = int(path.read_text(encoding="utf-8").strip() or "0")
    except (OSError, ValueError):
        value = 0
    value += 1
    path.write_text(str(value), encoding="utf-8")
    return value


def usage_events(text: str) -> None:
    emit({"type": "step_start", "part": {"id": "step-1", "type": "step-start"}})
    if text:
        emit(
            {
                "type": "message.part.updated",
                "properties": {
                    "part": {"id": "part-1", "type": "text", "text": text}
                },
            }
        )
    emit(
        {
            "type": "step_finish",
            "part": {
                "id": "step-1",
                "type": "step-finish",
                "tokens": {"input": 12, "output": 34, "cache": {"read": 5}},
                "cost": 0.001234,
            },
        }
    )


def main() -> int:
    mode = os.environ.get("FAKE_OC_MODE", "ok")
    task = task_from_argv(sys.argv[1:])

    if "models" in sys.argv[1:]:
        if mode == "models_missing":
            print("other/model")
        else:
            print("test/model")
        return 0

    if mode == "ok":
        usage_events(f"FAKE_OK: {task}")
        return 0

    if mode == "empty_then_ok":
        attempt = bump_counter()
        usage_events("" if attempt == 1 else f"FAKE_OK_AFTER_RETRY: {task}")
        return 0

    if mode == "always_empty":
        usage_events("")
        return 0

    if mode == "telemetry":
        emit({"type": "step_start", "part": {"id": "step-1", "type": "step-start"}})
        emit(
            {
                "type": "message.part.updated",
                "properties": {
                    "part": {"id": "part-1", "type": "text", "text": "telemetry answer"}
                },
            }
        )
        emit(
            {
                "type": "tool_use",
                "part": {"id": "tool-1", "type": "tool_use", "tool": "read"},
            }
        )
        emit(
            {
                "type": "step_finish",
                "part": {
                    "id": "step-1",
                    "type": "step-finish",
                    "tokens": {
                        "input": 7,
                        "output": 8,
                        "cache": {"read": 2},
                        "reasoning": 3,
                    },
                    "cost": 0.25,
                },
            }
        )
        return 0

    if mode == "multi_step":
        emit({"type": "step_start", "part": {"id": "step-1", "type": "step-start"}})
        emit(
            {
                "type": "message.part.updated",
                "properties": {
                    "part": {
                        "id": "part-1",
                        "type": "text",
                        "text": "FIRST STEP DETAIL\n" + ("working " * 200),
                    }
                },
            }
        )
        emit(
            {
                "type": "step_finish",
                "part": {
                    "id": "step-1",
                    "type": "step-finish",
                    "tokens": {"input": 5, "output": 5},
                    "cost": 0.1,
                },
            }
        )
        emit(
            {
                "type": "message.part.updated",
                "properties": {
                    "part": {
                        "id": "part-2",
                        "type": "text",
                        "text": "FINAL SUMMARY: all checks passed",
                    }
                },
            }
        )
        emit(
            {
                "type": "step_finish",
                "part": {
                    "id": "step-2",
                    "type": "step-finish",
                    "tokens": {"input": 6, "output": 7, "reasoning": 1},
                    "cost": 0.2,
                },
            }
        )
        return 0

    if mode == "huge":
        body = "HUGE-" + task + "\n" + ("0123456789abcdef" * 2000)
        usage_events(body)
        return 0

    if mode == "timeout":
        time.sleep(60)
        return 0

    if mode == "fail":
        sys.stderr.write("fake worker failure\n")
        sys.stderr.flush()
        return 7

    if mode == "touch_forbidden":
        target = Path(os.environ.get("FAKE_OC_TOUCH", "forbidden.txt"))
        if not target.is_absolute():
            target = Path.cwd() / target
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("worker wrote this\n", encoding="utf-8")
        usage_events(f"FAKE_TOUCHED: {target}")
        return 0

    if mode == "slow_ok":
        time.sleep(float(os.environ.get("FAKE_OC_SLEEP", "10")))
        usage_events(f"FAKE_SLOW_OK: {task}")
        return 0

    sys.stderr.write(f"unknown FAKE_OC_MODE: {mode}\n")
    return 9


if __name__ == "__main__":
    raise SystemExit(main())
