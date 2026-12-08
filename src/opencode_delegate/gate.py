"""Run a bounded verification gate as a real shell command.

A gate is the only place where this package intentionally uses ``shell=True``:
the command comes from an explicit user flag (or a repository-owned
``./bin/agentctl``), never from model output.  Everything else uses argv arrays.

The returned log is capped at 8000 characters so a noisy test suite cannot blow
up the orchestrator context.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

__all__ = ["MAX_LOG_CHARS", "run_gate"]

MAX_LOG_CHARS = 8000
_AUTO_GATE = "./bin/agentctl status"


def _bound(text: str, limit: int = MAX_LOG_CHARS) -> str:
    if len(text) <= limit:
        return text
    marker = f"\n... [output truncated at {limit} characters] ...\n"
    keep = max(0, limit - len(marker))
    head = keep // 2
    tail = keep - head
    return text[:head] + marker + text[-tail:]


def _write_log(log_path: str | os.PathLike[str] | None, text: str) -> None:
    if log_path is None:
        return
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_bound(text), encoding="utf-8", errors="replace")


def _kill_group(pid: int, sig: int) -> None:
    try:
        os.killpg(os.getpgid(pid), sig)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def run_gate(
    command: str | None,
    cwd: str | os.PathLike[str] | None,
    log_path: str | os.PathLike[str] | None,
    timeout: float = 300,
    *,
    auto_detect: bool = True,
) -> dict[str, Any]:
    """Execute ``command`` and return ``{status, exit_code, log_path}``.

    ``status`` is one of ``pass``, ``fail``, ``error``, or ``skipped``.
    When ``command`` is empty and ``auto_detect`` is true, a repository-local
    executable ``./bin/agentctl`` is used as ``./bin/agentctl status``.
    """
    workdir = Path(cwd) if cwd is not None else Path.cwd()
    resolved_log = str(Path(log_path)) if log_path is not None else None

    command = (command or "").strip()
    if not command:
        candidate = workdir / "bin" / "agentctl"
        if auto_detect and candidate.is_file():
            command = _AUTO_GATE
        else:
            _write_log(resolved_log, "gate skipped: no command and no ./bin/agentctl\n")
            return {
                "status": "skipped",
                "exit_code": None,
                "log_path": resolved_log,
            }

    started = time.monotonic()
    try:
        process = subprocess.Popen(
            command,
            shell=True,
            cwd=str(workdir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
    except OSError as exc:
        _write_log(resolved_log, f"gate error: could not start command: {exc}\n")
        return {
            "status": "error",
            "exit_code": None,
            "log_path": resolved_log,
        }

    timed_out = False
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_group(process.pid, signal.SIGTERM)
        try:
            output, _ = process.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            _kill_group(process.pid, signal.SIGKILL)
            output, _ = process.communicate()
    except KeyboardInterrupt:
        _kill_group(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            _kill_group(process.pid, signal.SIGKILL)
        raise

    output = output or ""
    elapsed = time.monotonic() - started
    header = f"$ {command}\n[exit={process.returncode} elapsed={elapsed:.3f}s]\n"
    _write_log(resolved_log, header + output)

    if timed_out:
        return {
            "status": "error",
            "exit_code": 124,
            "log_path": resolved_log,
        }

    exit_code = process.returncode
    if exit_code is None:
        return {
            "status": "error",
            "exit_code": None,
            "log_path": resolved_log,
        }

    return {
        "status": "pass" if exit_code == 0 else "fail",
        "exit_code": int(exit_code),
        "log_path": resolved_log,
    }
