"""Bounded execution engine for delegated OpenCode work.

The executor owns the six invariants described in the README:

1. recursion depth ceiling;
2. lossless, bounded artifacts;
3. a finite empty-stream retry budget;
4. hard gate enforcement;
5. repository scope enforcement;
6. append-only metering.

It deliberately shells out only to argv arrays.  ``shell=True`` lives in
:mod:`opencode_delegate.gate` because a gate is an explicit user command.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .gate import run_gate
from .ledger import append_ledger
from .parser import parse_stream
from .scope import (
    changed_files,
    check_scope,
    cleanup_worktree,
    create_worktree,
    diff_summary,
)

__all__ = [
    "DEFAULT_DRIVER",
    "DEFAULT_MAX_ARTIFACT_CHARS",
    "DEFAULT_MODEL",
    "MAX_EMPTY_RETRIES_LIMIT",
    "TERMINAL_STATUSES",
    "build_artifact",
    "cancel_job",
    "get_job",
    "job_directory",
    "latest_job_id",
    "list_jobs",
    "new_job_id",
    "resolve_state_dir",
    "run_task",
    "run_worker",
    "state_root",
]

DEFAULT_MODEL = "opencode/default"
DEFAULT_DRIVER = "opencode"
DEFAULT_MAX_ARTIFACT_CHARS = 12000
MAX_EMPTY_RETRIES_LIMIT = 2
GATE_TIMEOUT_SECONDS = 300.0
KILL_GRACE_SECONDS = 2.0

TERMINAL_STATUSES = frozenset(
    {
        "ok",
        "failed",
        "timeout",
        "cancelled",
        "gate_failed",
        "scope_violation",
        "error",
    }
)

# Keep handles alive so CPython does not emit ResourceWarning while a
# background worker is still running and the CLI has already returned.
_BACKGROUND_PROCESSES: list[subprocess.Popen[Any]] = []


class _WorkerTerminated(Exception):
    """Raised by the SIGTERM handler so finalization code always runs."""

_STATE_ENV_KEYS = ("OPENCODE_DELEGATE_STATE", "OC_EXEC_STATE")
_DEPTH_ENV = "OPENCODE_DELEGATE_DEPTH"
_BIN_ENV = "OPENCODE_DELEGATE_BIN"
_MODEL_ENV = "OPENCODE_DELEGATE_MODEL"
_DRIVER_ENV = "OPENCODE_DELEGATE_DRIVER"


# ---------------------------------------------------------------------------
# State and filesystem helpers
# ---------------------------------------------------------------------------


def state_root() -> Path:
    """Resolve the state directory using the documented precedence."""
    for key in _STATE_ENV_KEYS:
        value = os.environ.get(key)
        if value:
            return Path(value).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg:
        return Path(xdg).expanduser() / "opencode-delegate"
    return Path.home() / ".local" / "state" / "opencode-delegate"


def resolve_state_dir(value: str | os.PathLike[str] | None = None) -> Path:
    if value is not None:
        return Path(value).expanduser()
    return state_root()


def _jobs_root(state: Path) -> Path:
    return state / "jobs"


def job_directory(job_id: str, state: Path | None = None) -> Path:
    return _jobs_root(state or state_root()) / job_id


def new_job_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"{stamp}-{secrets.token_hex(3)}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f".tmp-{os.getpid()}-{secrets.token_hex(3)}")
    temp.write_text(text, encoding="utf-8", errors="replace")
    os.replace(temp, path)


def _write_json(path: Path, value: dict[str, Any]) -> None:
    _atomic_write_text(
        path, json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    )


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


@contextlib.contextmanager
def _job_lock(job_dir: Path, *, exclusive: bool = True) -> Iterator[None]:
    """Serialize job.json mutations across the worker and ``cancel``."""
    job_dir.mkdir(parents=True, exist_ok=True)
    lock_path = job_dir / ".lock"
    with open(lock_path, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _load_job(job_id: str, state: Path) -> dict[str, Any] | None:
    return _read_json(job_directory(job_id, state) / "job.json")


def get_job(job_id: str, state: Path | None = None) -> dict[str, Any] | None:
    return _load_job(job_id, state or state_root())


def _save_job(job_id: str, state: Path, result: dict[str, Any]) -> None:
    _write_json(job_directory(job_id, state) / "job.json", result)


def list_jobs(state: Path | None = None) -> list[str]:
    root = _jobs_root(state or state_root())
    try:
        candidates = [
            path.name
            for path in root.iterdir()
            if path.is_dir() and (path / "job.json").is_file()
        ]
    except OSError:
        return []
    return sorted(candidates)


def latest_job_id(state: Path | None = None) -> str | None:
    jobs = list_jobs(state)
    if not jobs:
        return None
    root = _jobs_root(state or state_root())

    def mtime(name: str) -> int:
        try:
            return (root / name / "job.json").stat().st_mtime_ns
        except OSError:
            return 0

    jobs.sort(key=mtime)
    return jobs[-1]


# ---------------------------------------------------------------------------
# Result shape
# ---------------------------------------------------------------------------


def _base_result(
    job_id: str,
    *,
    model: str,
    driver: str,
    status: str = "running",
    exit_code: int = 0,
    message: str | None = None,
) -> dict[str, Any]:
    return {
        "job": job_id,
        "status": status,
        "exit": int(exit_code),
        "attempts": 0,
        "wall_seconds": 0.0,
        "stream_bytes": 0,
        "artifact_chars": 0,
        "tokens": {"input": 0, "output": 0, "cached": 0, "reasoning": 0},
        "steps": 0,
        "tool_calls": 0,
        "cost": 0.0,
        "model": model,
        "driver": driver,
        "gate": {"status": "skipped", "exit_code": None, "log_path": None},
        "scope": {"ok": True, "changed_files": [], "violations": []},
        "diff_summary": {
            "files_changed": 0,
            "insertions": 0,
            "deletions": 0,
        },
        "result_path": None,
        "result_full_path": None,
        "truncated": False,
        "message": message,
    }


def _depth_from_env(env: dict[str, str]) -> int:
    raw = env.get(_DEPTH_ENV, "0")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _normalise_exit(code: int | None) -> int:
    if code is None:
        return 1
    if code < 0:
        return 128 + abs(code)
    return int(code)


def _tail(text: str, limit: int = 600) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[-limit:]


# ---------------------------------------------------------------------------
# Artifacts
# ---------------------------------------------------------------------------


def _head_tail(body: str, max_chars: int, full_path: Path) -> str:
    """Clip ``body`` to head ~35% + tail ~65%, with an explicit pointer."""
    marker_fmt = "\n\n[... omitted {omitted} characters; full output in {path} ...]\n"
    approx = marker_fmt.format(omitted=len(body), path=full_path)
    budget = max(0, max_chars - len(approx))
    head_budget = int(budget * 0.35)
    tail_budget = budget - head_budget
    omitted = max(0, len(body) - (head_budget + tail_budget))
    marker = marker_fmt.format(omitted=omitted, path=full_path)
    budget = max(0, max_chars - len(marker))
    head_budget = int(budget * 0.35)
    tail_budget = budget - head_budget
    tail = body[-tail_budget:] if tail_budget else ""
    artifact = body[:head_budget] + marker + tail
    if len(artifact) > max_chars:
        # Only reachable for pathological caps smaller than the pointer.
        artifact = artifact[:max_chars]
    return artifact


def build_artifact(
    job_id: str,
    text: str,
    max_chars: int,
    directory: str | os.PathLike[str],
    *,
    compact_text: str | None = None,
) -> dict[str, Any]:
    """Write ``result.md`` and, when needed, a never-overwritten full copy.

    ``text`` is always the lossless transcript.  ``compact_text`` renders the
    final assistant step in ``result.md`` when the stream had several steps; the
    full transcript still lands in ``result.full.md``.  Long output is clipped
    from both ends so the final verification summary survives.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    result_path = directory / "result.md"
    body = compact_text if compact_text is not None else text
    distinct = compact_text is not None and compact_text != text
    clipped = len(body) > max_chars
    truncated = clipped or distinct
    full_path: Path | None = None

    if truncated:
        full_path = directory / "result.full.md"
        # Never replace an existing full artifact with clipped or shorter text.
        if not full_path.exists():
            _atomic_write_text(full_path, text)
        if clipped:
            artifact = _head_tail(body, max_chars, full_path)
        else:
            footer = (
                f"\n\n[compact view of the final step; "
                f"full {len(text)}-character transcript in {full_path}]\n"
            )
            if len(body) + len(footer) > max_chars:
                artifact = _head_tail(body, max_chars, full_path)
            else:
                artifact = body + footer
    else:
        artifact = body

    _atomic_write_text(result_path, artifact)
    return {
        "text": artifact,
        "truncated": truncated,
        "result_path": str(result_path),
        "result_full_path": str(full_path) if full_path else None,
    }


# ---------------------------------------------------------------------------
# Process control
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _sigterm_guard() -> Iterator[None]:
    """Turn SIGTERM into an exception while the worker is running.

    Signal handlers can only be installed from the main thread.  A background
    worker or a test thread simply runs without the guard; its parent still
    owns the process group and the jobs lock.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def _handle(signum: int, frame: Any) -> None:
        raise _WorkerTerminated()

    try:
        previous = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, _handle)
    except (ValueError, OSError):
        yield
        return

    try:
        yield
    finally:
        try:
            signal.signal(signal.SIGTERM, previous)
        except (ValueError, OSError):
            pass


def _kill_group(pid: int, sig: int) -> None:
    try:
        os.killpg(os.getpgid(pid), sig)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def _terminate_process(process: subprocess.Popen[Any]) -> None:
    if process.poll() is not None:
        return
    _kill_group(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=KILL_GRACE_SECONDS)
        return
    except subprocess.TimeoutExpired:
        pass
    _kill_group(process.pid, signal.SIGKILL)
    try:
        process.wait(timeout=KILL_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        pass


def _process_command(spec: dict[str, Any], env: dict[str, str]) -> list[str]:
    binary = spec.get("binary") or env.get(_BIN_ENV) or "opencode"
    try:
        command = shlex.split(str(binary))
    except ValueError:
        command = [str(binary)]
    if not command:
        command = ["opencode"]

    command.append("run")
    command.append(str(spec["task"]))
    # JSONL is what the parser and the ledger are designed for. Older
    # OpenCode builds without --format still work through plain-text fallback.
    command.extend(["--format", "json"])
    model = spec.get("model")
    if model:
        command.extend(["--model", str(model)])
    if spec.get("agent"):
        command.extend(["--agent", str(spec["agent"])])
    if spec.get("session"):
        command.extend(["--session", str(spec["session"])])
    if spec.get("continue_last"):
        command.append("--continue")
    return command


def _child_env(env: dict[str, str], depth: int, job_id: str) -> dict[str, str]:
    child = dict(env)
    child[_DEPTH_ENV] = str(depth + 1)
    child["OPENCODE_DELEGATE_JOB"] = job_id
    return child


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def _write_runtime(job_dir: Path, payload: dict[str, Any]) -> None:
    _write_json(job_dir / "runtime.json", payload)


def _read_runtime(job_dir: Path) -> dict[str, Any]:
    return _read_json(job_dir / "runtime.json") or {}


def _cancel_requested(job_dir: Path) -> bool:
    return (job_dir / "cancel.flag").exists()


def _update_job_locked(
    job_id: str, state: Path, **fields: Any
) -> dict[str, Any] | None:
    job_dir = job_directory(job_id, state)
    with _job_lock(job_dir):
        current = _load_job(job_id, state)
        if current is None:
            return None
        current.update(fields)
        _save_job(job_id, state, current)
        return current


def _run_openode_process(
    command: list[str],
    cwd: Path,
    env: dict[str, str],
    stream_path: Path,
    stderr_path: Path,
    timeout: float,
    job_id: str,
    job_dir: Path,
) -> tuple[int, bool]:
    stream_path.parent.mkdir(parents=True, exist_ok=True)
    with open(stream_path, "wb") as stdout_handle, open(
        stderr_path, "wb"
    ) as stderr_handle:
        try:
            process = subprocess.Popen(
                command,
                cwd=str(cwd),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stdout_handle,
                stderr=stderr_handle,
                start_new_session=True,
            )
        except OSError as exc:
            stderr_handle.write(f"failed to start worker: {exc}\n".encode())
            return 127, False

        _write_runtime(
            job_dir,
            {
                "pid": process.pid,
                "pgid": process.pid,
                "job": job_id,
                "started": _now_iso(),
                "command": command,
            },
        )

        if _cancel_requested(job_dir):
            _kill_group(process.pid, signal.SIGTERM)

        timed_out = False
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _terminate_process(process)
        except (_WorkerTerminated, KeyboardInterrupt):
            _terminate_process(process)
            raise

    return _normalise_exit(process.returncode), timed_out


def _spawn_background(
    spec: dict[str, Any],
    state: Path,
    env: dict[str, str],
    job_id: str,
    result: dict[str, Any],
) -> dict[str, Any]:
    job_dir = job_directory(job_id, state)
    job_dir.mkdir(parents=True, exist_ok=True)
    _write_json(job_dir / "spec.json", spec)
    _save_job(job_id, state, result)

    command = [sys.executable, "-m", "opencode_delegate.cli", "__worker", job_id]
    child_env = dict(env)
    package_root = str(Path(__file__).resolve().parents[1])
    existing = child_env.get("PYTHONPATH")
    child_env["PYTHONPATH"] = (
        package_root + (os.pathsep + existing if existing else "")
    )
    child_env["OPENCODE_DELEGATE_STATE"] = str(state)

    log_path = job_dir / "worker.log"
    with open(log_path, "wb") as log_handle:
        process = subprocess.Popen(
            command,
            cwd=str(spec.get("cwd") or Path.cwd()),
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    _BACKGROUND_PROCESSES.append(process)
    _write_runtime(
        job_dir,
        {
            "worker_pid": process.pid,
            "job": job_id,
            "started": _now_iso(),
            "background": True,
        },
    )
    return result


def _attempt_number(path: Path) -> int:
    if path.name == "stream.jsonl":
        return 0
    parts = path.name.split(".")
    if len(parts) >= 3 and parts[0] == "stream" and parts[1].isdigit():
        return int(parts[1])
    return 0


def _latest_stream_path(job_dir: Path) -> Path | None:
    """Return the newest attempt stream, falling back to the final copy."""
    candidates = [
        path
        for path in job_dir.glob("stream*.jsonl")
        if path.is_file() and path.name != "stream.jsonl"
    ]
    if not candidates:
        final = job_dir / "stream.jsonl"
        return final if final.is_file() else None
    return max(candidates, key=_attempt_number)


def _count_attempts(job_dir: Path) -> int:
    numbers = [
        _attempt_number(path)
        for path in job_dir.glob("stream*.jsonl")
        if path.is_file()
    ]
    return max(numbers, default=0)


def _finalize_interrupted(
    job_id: str,
    spec: dict[str, Any],
    state: Path,
    job_dir: Path,
    started: float,
    max_artifact_chars: int,
) -> dict[str, Any]:
    """Persist telemetry from partial streams after a signal or crash."""
    current = _load_job(job_id, state) or _base_result(
        job_id,
        model=str(spec.get("model") or DEFAULT_MODEL),
        driver=str(spec.get("driver") or DEFAULT_DRIVER),
    )
    stream_path = _latest_stream_path(job_dir)
    parsed = parse_stream(stream_path) if stream_path is not None else {
        "text": "",
        "compact_text": "",
        "cost": 0.0,
        "tokens": {"input": 0, "output": 0, "cached": 0, "reasoning": 0},
        "steps": 0,
        "tool_calls": 0,
        "stream_bytes": 0,
    }
    artifact = build_artifact(
        job_id,
        parsed["text"],
        max_artifact_chars,
        job_dir,
        compact_text=parsed.get("compact_text"),
    )

    if current.get("status") not in TERMINAL_STATUSES:
        current.update(
            status="cancelled",
            exit=130,
            message="worker terminated by signal before completion",
        )

    parsed_tokens = parsed.get("tokens") or {}
    existing_tokens = current.get("tokens") or {}
    has_usage = any(int(parsed_tokens.get(key, 0) or 0) for key in parsed_tokens)
    current.update(
        attempts=max(
            int(current.get("attempts") or 0), _count_attempts(job_dir)
        ),
        wall_seconds=round(time.monotonic() - started, 3),
        stream_bytes=max(
            int(parsed.get("stream_bytes") or 0),
            int(current.get("stream_bytes") or 0),
        ),
        artifact_chars=len(artifact["text"]),
        tokens=parsed_tokens if has_usage else existing_tokens,
        steps=int(parsed.get("steps") or 0),
        tool_calls=int(parsed.get("tool_calls") or 0),
        cost=float(parsed.get("cost") or 0.0),
        result_path=artifact["result_path"],
        result_full_path=artifact["result_full_path"],
        truncated=artifact["truncated"],
    )
    current.setdefault(
        "gate", {"status": "skipped", "exit_code": None, "log_path": None}
    )
    current.setdefault(
        "scope", {"ok": True, "changed_files": [], "violations": []}
    )
    current.setdefault(
        "diff_summary",
        {"files_changed": 0, "insertions": 0, "deletions": 0},
    )
    return current


def _execute(
    job_id: str,
    spec: dict[str, Any],
    state: Path,
    env: dict[str, str],
) -> dict[str, Any]:
    job_dir = job_directory(job_id, state)
    job_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()

    current = _load_job(job_id, state) or _base_result(
        job_id,
        model=str(spec.get("model") or DEFAULT_MODEL),
        driver=str(spec.get("driver") or DEFAULT_DRIVER),
    )
    if current.get("status") in TERMINAL_STATUSES:
        return current
    if not (job_dir / "job.json").exists():
        _save_job(job_id, state, current)

    _update_job_locked(job_id, state, status="running")

    cwd = Path(spec.get("cwd") or Path.cwd())
    if not cwd.is_dir():
        result = dict(current)
        result.update(
            status="error",
            exit=2,
            message=f"working directory does not exist: {cwd}",
            wall_seconds=round(time.monotonic() - started, 3),
        )
        with _job_lock(job_dir):
            _save_job(job_id, state, result)
        _append_ledger_for(state, result)
        return result

    max_artifact_chars = int(
        spec.get("max_artifact_chars") or DEFAULT_MAX_ARTIFACT_CHARS
    )
    if max_artifact_chars <= 0:
        max_artifact_chars = DEFAULT_MAX_ARTIFACT_CHARS

    worktree: dict[str, str] | None = None
    work_cwd = cwd
    if spec.get("worktree"):
        try:
            worktree = create_worktree(cwd, job_id)
            work_cwd = Path(worktree["path"])
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            result = dict(current)
            result.update(
                status="error",
                exit=2,
                message=f"worktree creation failed: {exc}",
                wall_seconds=round(time.monotonic() - started, 3),
            )
            with _job_lock(job_dir):
                _save_job(job_id, state, result)
            _append_ledger_for(state, result)
            return result

    ledger_written = False
    try:
        pre_dirty = changed_files(work_cwd)
        max_retries = int(spec.get("max_empty_retries", 1) or 0)
        max_retries = max(0, min(max_retries, MAX_EMPTY_RETRIES_LIMIT))

        depth = _depth_from_env(env)
        attempts = 0
        exit_code = 0
        timed_out = False
        cancelled = False
        parsed: dict[str, Any] = {
            "text": "",
            "compact_text": "",
            "cost": 0.0,
            "tokens": {"input": 0, "output": 0, "cached": 0, "reasoning": 0},
            "steps": 0,
            "tool_calls": 0,
            "stream_bytes": 0,
        }
        final_stream = job_dir / "stream.jsonl"
        final_stderr = job_dir / "stderr.log"

        with _sigterm_guard():
            while True:
                attempts += 1
                if _cancel_requested(job_dir):
                    cancelled = True
                    break
                current = _load_job(job_id, state) or current
                if current.get("status") in TERMINAL_STATUSES:
                    cancelled = current.get("status") == "cancelled"
                    break

                attempt_stream = job_dir / f"stream.{attempts}.jsonl"
                attempt_stderr = job_dir / f"stderr.{attempts}.log"
                command = _process_command(spec, env)
                child_env = _child_env(env, depth, job_id)
                exit_code, timed_out = _run_openode_process(
                    command,
                    work_cwd,
                    child_env,
                    attempt_stream,
                    attempt_stderr,
                    float(spec.get("timeout") or 300),
                    job_id,
                    job_dir,
                )
                shutil.copyfile(attempt_stream, final_stream)
                shutil.copyfile(attempt_stderr, final_stderr)
                parsed = parse_stream(attempt_stream)

                if _cancel_requested(job_dir):
                    cancelled = True
                    break
                current = _load_job(job_id, state) or current
                if current.get("status") in TERMINAL_STATUSES:
                    cancelled = current.get("status") == "cancelled"
                    break
                if timed_out:
                    break
                if (
                    not parsed["text"]
                    and exit_code == 0
                    and attempts <= max_retries
                ):
                    continue
                break

        parsed = parse_stream(final_stream)

        status = "ok"
        message: str | None = None
        if cancelled:
            status = "cancelled"
            exit_code = 130
            message = "cancelled by user"
        elif timed_out:
            status = "timeout"
            exit_code = 124
            message = f"worker exceeded {spec.get('timeout')}s and was terminated"
        elif exit_code != 0:
            status = "failed"
            stderr_text = ""
            try:
                stderr_text = final_stderr.read_text(
                    encoding="utf-8", errors="replace"
                )
            except OSError:
                pass
            message = _tail(stderr_text) or f"worker exited {exit_code}"
        elif not parsed["text"]:
            status = "failed"
            exit_code = 1
            message = (
                f"empty assistant stream after {attempts} attempt(s); "
                f"retry cap is {max_retries}"
            )

        artifact = build_artifact(
            job_id,
            parsed["text"],
            max_artifact_chars,
            job_dir,
            compact_text=parsed.get("compact_text"),
        )

        gate = {"status": "skipped", "exit_code": None, "log_path": None}
        scope = {"ok": True, "changed_files": [], "violations": []}

        if status == "ok":
            gate = run_gate(
                spec.get("gate") or "",
                work_cwd,
                job_dir / "gate.log",
                timeout=float(spec.get("gate_timeout") or GATE_TIMEOUT_SECONDS),
                auto_detect=not bool(spec.get("no_auto")),
            )
            if gate["status"] in {"fail", "error"}:
                status = "gate_failed"
                exit_code = 3
                message = (
                    f"gate {gate['status']} with exit {gate['exit_code']}; "
                    f"see {gate['log_path']}"
                )
            else:
                scope = check_scope(
                    work_cwd,
                    spec.get("allow_paths"),
                    spec.get("deny_paths"),
                    pre_dirty,
                )
                if not scope["ok"]:
                    status = "scope_violation"
                    exit_code = 5
                    message = (
                        "scope violation: " + ", ".join(scope["violations"])
                    )

        diff = diff_summary(work_cwd)
        wall_seconds = round(time.monotonic() - started, 3)
        result = {
            "job": job_id,
            "status": status,
            "exit": int(exit_code),
            "attempts": attempts,
            "wall_seconds": wall_seconds,
            "stream_bytes": int(parsed["stream_bytes"]),
            "artifact_chars": len(artifact["text"]),
            "tokens": parsed["tokens"],
            "steps": int(parsed["steps"]),
            "tool_calls": int(parsed["tool_calls"]),
            "cost": float(parsed["cost"]),
            "model": str(spec.get("model") or DEFAULT_MODEL),
            "driver": str(spec.get("driver") or DEFAULT_DRIVER),
            "gate": gate,
            "scope": scope,
            "diff_summary": diff,
            "result_path": artifact["result_path"],
            "result_full_path": artifact["result_full_path"],
            "truncated": artifact["truncated"],
            "message": message,
        }

        with _job_lock(job_dir):
            latest = _load_job(job_id, state)
            cancel_wins = _cancel_requested(job_dir)
            if latest is not None and latest.get("status") == "cancelled":
                result = latest
            elif cancel_wins and not cancelled:
                result.update(
                    status="cancelled",
                    exit=130,
                    message="cancelled by user",
                )
            _save_job(job_id, state, result)

        _append_ledger_for(state, result)
        ledger_written = True
        return result
    except _WorkerTerminated:
        result = _finalize_interrupted(
            job_id, spec, state, job_dir, started, max_artifact_chars
        )
        with _job_lock(job_dir):
            _save_job(job_id, state, result)
        _append_ledger_for(state, result)
        ledger_written = True
        return result
    finally:
        if not ledger_written:
            try:
                result = _finalize_interrupted(
                    job_id, spec, state, job_dir, started, max_artifact_chars
                )
                with _job_lock(job_dir):
                    _save_job(job_id, state, result)
                _append_ledger_for(state, result)
            except Exception:
                # Finalization must not mask the original failure.
                pass
        if worktree is not None:
            cleanup_worktree(cwd, worktree)


def _append_ledger_for(state: Path, result: dict[str, Any]) -> None:
    try:
        append_ledger(
            state,
            {
                "job": result.get("job", ""),
                "status": result.get("status", ""),
                "exit": result.get("exit", 0),
                "gate": (result.get("gate") or {}).get("status", "skipped"),
                "scope_ok": (result.get("scope") or {}).get("ok", True),
                "attempts": result.get("attempts", 0),
                "wall_seconds": result.get("wall_seconds", 0),
                "stream_bytes": result.get("stream_bytes", 0),
                "artifact_chars": result.get("artifact_chars", 0),
                "tokens": result.get("tokens"),
                "steps": result.get("steps", 0),
                "tool_calls": result.get("tool_calls", 0),
                "cost": result.get("cost", 0),
                "model": result.get("model", ""),
                "driver": result.get("driver", ""),
            },
        )
    except OSError:
        # Metering must never turn a successful task into a crash.  The job
        # result remains authoritative.
        pass


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def _normalise_spec(
    task: str,
    *,
    model: str | None,
    agent: str | None,
    session: str | None,
    continue_last: bool,
    timeout: float,
    gate: str | None,
    allow_paths: Any,
    deny_paths: Any,
    worktree: bool,
    no_auto: bool,
    max_empty_retries: int,
    max_artifact_chars: int,
    driver: str | None,
    cwd: str | os.PathLike[str] | None,
    binary: str | None,
    env: dict[str, str],
) -> dict[str, Any]:
    return {
        "task": task,
        "model": model or env.get(_MODEL_ENV) or DEFAULT_MODEL,
        "agent": agent,
        "session": session,
        "continue_last": bool(continue_last),
        "timeout": float(timeout),
        "gate": gate,
        "allow_paths": allow_paths,
        "deny_paths": deny_paths,
        "worktree": bool(worktree),
        "no_auto": bool(no_auto),
        "max_empty_retries": max(0, min(int(max_empty_retries), MAX_EMPTY_RETRIES_LIMIT)),
        "max_artifact_chars": int(max_artifact_chars),
        "driver": driver or env.get(_DRIVER_ENV) or DEFAULT_DRIVER,
        "cwd": str(Path(cwd).resolve()) if cwd is not None else str(Path.cwd().resolve()),
        "binary": binary or env.get(_BIN_ENV) or "opencode",
    }


def run_task(
    task: str,
    *,
    model: str | None = None,
    agent: str | None = None,
    session: str | None = None,
    continue_last: bool = False,
    timeout: float = 300,
    gate: str | None = None,
    allow_paths: Any = None,
    deny_paths: Any = None,
    worktree: bool = False,
    no_auto: bool = False,
    max_empty_retries: int = 1,
    max_artifact_chars: int = DEFAULT_MAX_ARTIFACT_CHARS,
    driver: str | None = None,
    cwd: str | os.PathLike[str] | None = None,
    state_dir: str | os.PathLike[str] | None = None,
    binary: str | None = None,
    background: bool = False,
    job_id: str | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run one delegated task, or enqueue it when ``background`` is true."""
    active_env = dict(env if env is not None else os.environ)
    state = resolve_state_dir(state_dir)
    spec = _normalise_spec(
        task,
        model=model,
        agent=agent,
        session=session,
        continue_last=continue_last,
        timeout=timeout,
        gate=gate,
        allow_paths=allow_paths,
        deny_paths=deny_paths,
        worktree=worktree,
        no_auto=no_auto,
        max_empty_retries=max_empty_retries,
        max_artifact_chars=max_artifact_chars,
        driver=driver,
        cwd=cwd,
        binary=binary,
        env=active_env,
    )

    depth = _depth_from_env(active_env)
    if depth >= 1:
        result = _base_result(
            job_id or "recursion-blocked",
            model=spec["model"],
            driver=spec["driver"],
            status="recursion_blocked",
            exit_code=4,
            message=(
                f"OPENCODE_DELEGATE_DEPTH={depth}: refusing nested delegation. "
                "Run the outer task at depth 0."
            ),
        )
        return result

    job_id = job_id or new_job_id()
    result = _base_result(
        job_id,
        model=spec["model"],
        driver=spec["driver"],
        status="running",
    )
    job_dir = job_directory(job_id, state)
    job_dir.mkdir(parents=True, exist_ok=True)
    _save_job(job_id, state, result)

    if background:
        return _spawn_background(spec, state, active_env, job_id, result)

    _write_json(job_dir / "spec.json", spec)
    return _execute(job_id, spec, state, active_env)


def run_worker(
    job_id: str,
    *,
    state_dir: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Entry point for the internal ``__worker`` subcommand."""
    active_env = dict(env if env is not None else os.environ)
    state = resolve_state_dir(state_dir)
    job_dir = job_directory(job_id, state)
    spec = _read_json(job_dir / "spec.json")
    if spec is None:
        result = _base_result(
            job_id,
            model=active_env.get(_MODEL_ENV) or DEFAULT_MODEL,
            driver=active_env.get(_DRIVER_ENV) or DEFAULT_DRIVER,
            status="error",
            exit_code=2,
            message=f"missing job spec for {job_id}",
        )
        return result
    return _execute(job_id, spec, state, active_env)


def cancel_job(
    job_id: str | None = None,
    *,
    state_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    """Cancel a running job.  Terminal states are never overwritten."""
    state = resolve_state_dir(state_dir)
    job_id = job_id or latest_job_id(state)
    if not job_id:
        return None
    job_dir = job_directory(job_id, state)
    if not (job_dir / "job.json").exists():
        return None

    with _job_lock(job_dir):
        current = _load_job(job_id, state)
        if current is None:
            return None
        if current.get("status") in TERMINAL_STATUSES:
            return current
        flag = job_dir / "cancel.flag"
        flag.write_text(_now_iso() + "\n", encoding="utf-8")
        current.update(
            status="cancelled",
            exit=130,
            message="cancelled by user",
        )
        _save_job(job_id, state, current)
        runtime = _read_runtime(job_dir)
        pid = runtime.get("pid") or runtime.get("worker_pid")
        if isinstance(pid, int):
            _kill_group(pid, signal.SIGTERM)
        return current
