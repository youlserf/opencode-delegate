"""Command line interface for opencode-delegate.

Every command except ``result --full`` prints exactly one deterministic JSON
line on stdout.  Errors also use JSON so a calling agent never has to parse
human prose.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from . import executor
from .ledger import summarize_ledger
from .scope import cleanup_worktree, create_worktree

__all__ = ["build_parser", "main"]

_DRIVER_TARGETS: dict[str, tuple[str, str]] = {
    "claude": ("~/.claude/skills/opencode-delegate", "claude-code"),
    "codex": ("~/.codex/skills/opencode-delegate", "codex"),
    "gemini": ("~/.gemini/skills/opencode-delegate", "gemini-cli"),
    "antigravity": ("~/.gemini/config/skills/opencode-delegate", "antigravity"),
}

_PLUGIN_TARGETS: dict[str, str] = {
    "claude": "~/.claude/plugins/opencode-delegate",
    "antigravity": "~/.gemini/config/plugins/opencode-delegate",
}

_DOCTOR_DRIVERS = ("auto", "claude", "codex", "gemini", "antigravity", "generic")


def _print_json(value: Any) -> None:
    sys.stdout.write(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        + "\n"
    )
    sys.stdout.flush()


class _JSONArgumentParser(argparse.ArgumentParser):
    """Keep the machine-readable contract even for invalid arguments."""

    def error(self, message: str) -> None:  # type: ignore[override]
        _print_json({"status": "error", "message": message, "exit": 2})
        raise SystemExit(2)


def _error(message: str, *, exit_code: int = 2) -> int:
    _print_json({"status": "error", "message": message, "exit": exit_code})
    return exit_code


def _resolve_job(value: str | None, state: Path) -> str | None:
    return value or executor.latest_job_id(state)


def _split_values(values: Sequence[str] | None) -> list[str] | None:
    if not values:
        return None
    result: list[str] = []
    for value in values:
        result.extend(item.strip() for item in value.split(",") if item.strip())
    return result or None


def _resource_candidates(relative: str) -> list[Path]:
    package = Path(__file__).resolve().parent
    repo_root = package.parents[1]
    data_root = Path(sysconfig.get_path("data"))
    candidates = [
        repo_root / relative,
        Path(sys.prefix) / "share" / "opencode-delegate" / relative,
        data_root / "share" / "opencode-delegate" / relative,
        Path.home() / ".local" / "share" / "opencode-delegate" / relative,
        package / relative,
    ]
    configured = os.environ.get("OPENCODE_DELEGATE_SHARE")
    if configured:
        candidates.insert(0, Path(configured).expanduser() / relative)
    return [path for path in candidates if path.exists()]


def _find_skill() -> Path | None:
    for path in _resource_candidates("skills/opencode-delegate/SKILL.md"):
        return path
    return None


def _find_adapter(name: str) -> Path | None:
    for path in _resource_candidates(f"adapters/{name}"):
        if path.is_dir():
            return path
    return None


def _find_resource(relative: str, *, expect_dir: bool = False) -> Path | None:
    for path in _resource_candidates(relative):
        if expect_dir and path.is_dir():
            return path
        if not expect_dir and path.is_file():
            return path
    return None


def _detect_driver() -> str:
    for driver, (target, _) in _DRIVER_TARGETS.items():
        if Path(os.path.expanduser(target)).exists():
            return driver
    for driver, plugin_target in _PLUGIN_TARGETS.items():
        if Path(os.path.expanduser(plugin_target)).exists():
            return driver
    return "generic"


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _cmd_run(args: argparse.Namespace) -> int:
    task = " ".join(args.task).strip()
    if not task:
        return _error("task must not be empty")
    if not 0 <= args.max_empty_retries <= executor.MAX_EMPTY_RETRIES_LIMIT:
        return _error(
            f"--max-empty-retries must be between 0 and "
            f"{executor.MAX_EMPTY_RETRIES_LIMIT}"
        )
    if args.timeout <= 0:
        return _error("--timeout must be positive")

    result = executor.run_task(
        task,
        model=args.model,
        agent=args.agent,
        session=args.session,
        continue_last=args.continue_last,
        timeout=args.timeout,
        gate=args.gate,
        allow_paths=_split_values(args.allow_paths),
        deny_paths=_split_values(args.deny_paths),
        worktree=args.worktree,
        no_auto=args.no_auto,
        max_empty_retries=args.max_empty_retries,
        max_artifact_chars=args.max_artifact_chars,
        driver=args.driver,
        background=args.background,
        cwd=args.cwd,
    )
    _print_json(result)
    return int(result.get("exit", 0))


def _cmd_status(args: argparse.Namespace) -> int:
    state = executor.state_root()
    job_id = _resolve_job(args.job, state)
    if not job_id:
        return _error("no jobs found")
    job = executor.get_job(job_id, state)
    if job is None:
        return _error(f"job not found: {job_id}", exit_code=1)
    _print_json(job)
    return 0


def _cmd_result(args: argparse.Namespace) -> int:
    state = executor.state_root()
    job_id = _resolve_job(args.job, state)
    if not job_id:
        return _error("no jobs found")
    job = executor.get_job(job_id, state)
    if job is None:
        return _error(f"job not found: {job_id}", exit_code=1)

    result_path = job.get("result_path")
    full_path = job.get("result_full_path")
    path = full_path if args.full and full_path else result_path
    text = ""
    if path:
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return _error(f"cannot read result: {exc}", exit_code=1)
    elif args.full:
        return _error(f"no result for job: {job_id}", exit_code=1)

    if args.full:
        sys.stdout.write(text)
        if text and not text.endswith("\n"):
            sys.stdout.write("\n")
        sys.stdout.flush()
        return 0

    _print_json(
        {
            "job": job_id,
            "status": job.get("status"),
            "truncated": bool(job.get("truncated")),
            "result_path": result_path,
            "result_full_path": full_path,
            "text": text,
        }
    )
    return 0


def _cmd_cancel(args: argparse.Namespace) -> int:
    job = executor.cancel_job(args.job)
    if job is None:
        return _error("job not found", exit_code=1)
    _print_json(job)
    return 0


def _cmd_ledger(args: argparse.Namespace) -> int:
    summary = summarize_ledger(executor.state_root(), limit=args.limit)
    _print_json(summary)
    return 0


def _probe_models(binary: str, timeout: float = 5.0) -> list[str] | None:
    """Return the model ids from ``opencode models``, or None if unverifiable."""
    try:
        command = shlex.split(str(binary))
    except ValueError:
        command = [str(binary)]
    if not command:
        return None
    command.append("models")
    try:
        completed = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    listed = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    return listed or None


def _cmd_doctor(args: argparse.Namespace) -> int:
    checks: list[dict[str, str]] = []

    python_ok = sys.version_info >= (3, 11)
    checks.append(
        {
            "name": "python",
            "status": "pass" if python_ok else "fail",
            "detail": sys.version.split()[0],
        }
    )

    git = shutil.which("git")
    checks.append(
        {
            "name": "git",
            "status": "pass" if git else "fail",
            "detail": git or "not found",
        }
    )

    binary = os.environ.get("OPENCODE_DELEGATE_BIN", "opencode")
    try:
        executable = shlex.split(binary)[0]
    except (ValueError, IndexError):
        executable = binary
    binary_path = (
        executable if os.path.isabs(executable) else shutil.which(executable)
    )
    checks.append(
        {
            "name": "opencode",
            "status": "pass" if binary_path else "warn",
            "detail": binary_path or binary,
        }
    )

    state = executor.state_root()
    try:
        state.mkdir(parents=True, exist_ok=True)
        probe = state / ".doctor-write-test"
        probe.write_text("ok\n", encoding="utf-8")
        probe.unlink()
        state_status = "pass"
        state_detail = str(state)
    except OSError as exc:
        state_status = "fail"
        state_detail = f"{state}: {exc}"
    checks.append(
        {"name": "state_dir", "status": state_status, "detail": state_detail}
    )

    model = args.model or os.environ.get(
        "OPENCODE_DELEGATE_MODEL", executor.DEFAULT_MODEL
    )
    model_status = "pass" if model else "fail"
    model_detail = model or "not configured"
    if model and binary_path:
        listed = _probe_models(binary, timeout=5.0)
        if listed is not None:
            known = {
                line.split()[0] for line in listed if line.split()
            }
            if model in known:
                model_detail = f"{model} (listed by `opencode models`)"
            else:
                model_status = "warn"
                model_detail = f"{model} not listed by `opencode models`"
        else:
            model_detail = f"{model} (models listing unavailable)"
    checks.append(
        {"name": "model", "status": model_status, "detail": model_detail}
    )

    driver = args.driver
    if driver == "auto":
        driver = _detect_driver()
    checks.append(
        {
            "name": "driver",
            "status": "pass",
            "detail": driver,
        }
    )

    skill = _find_skill()
    checks.append(
        {
            "name": "skill",
            "status": "pass" if skill else "warn",
            "detail": str(skill) if skill else "SKILL.md not found",
        }
    )

    overall = "ok"
    if any(check["status"] == "fail" for check in checks):
        overall = "degraded"

    _print_json(
        {
            "status": overall,
            "version": __version__,
            "python": sys.version.split()[0],
            "model": model,
            "driver": driver,
            "state_dir": str(state),
            "checks": checks,
        }
    )
    return 0


def _install_files(
    driver: str, target: Path, source_skill: Path, adapter: Path
) -> list[dict[str, str]]:
    plan: list[dict[str, str]] = [
        {
            "source": str(source_skill),
            "target": str(target / "SKILL.md"),
            "mode": "symlink",
        }
    ]
    for reference in ("drivers.md", "cli-reference.md"):
        reference_path = source_skill.parent / "references" / reference
        if reference_path.is_file():
            plan.append(
                {
                    "source": str(reference_path),
                    "target": str(target / "references" / reference),
                    "mode": "symlink",
                }
            )
    openai_manifest = source_skill.parent / "agents" / "openai.yaml"
    if openai_manifest.is_file():
        plan.append(
            {
                "source": str(openai_manifest),
                "target": str(target / "agents" / "openai.yaml"),
                "mode": "copy",
            }
        )

    for source in sorted(adapter.iterdir()):
        if not source.is_file():
            continue
        if source.name == "README.md":
            destination = target / "ADAPTER.md"
        elif source.suffix in {".json", ".toml", ".md", ".yaml", ".yml"}:
            destination = target / source.name
        else:
            continue
        plan.append(
            {
                "source": str(source),
                "target": str(destination),
                "mode": "copy",
            }
        )
    return plan


def _link_or_copy(source: Path, target: Path, mode: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or target.is_file():
        target.unlink()
    elif target.exists():
        raise IsADirectoryError(str(target))
    if mode == "symlink":
        try:
            os.symlink(str(source.resolve()), str(target))
            return
        except OSError:
            pass
    shutil.copy2(source, target)


def _install_plugin_files(
    driver: str, target: Path, source_skill: Path, adapter: Path
) -> list[dict[str, str]]:
    skill_root = target / "skills" / "opencode-delegate"
    plan: list[dict[str, str]] = [
        {
            "source": str(source_skill),
            "target": str(skill_root / "SKILL.md"),
            "mode": "symlink",
        }
    ]
    for reference in ("drivers.md", "cli-reference.md"):
        reference_path = source_skill.parent / "references" / reference
        if reference_path.is_file():
            plan.append(
                {
                    "source": str(reference_path),
                    "target": str(skill_root / "references" / reference),
                    "mode": "symlink",
                }
            )
    openai_manifest = source_skill.parent / "agents" / "openai.yaml"
    if openai_manifest.is_file():
        plan.append(
            {
                "source": str(openai_manifest),
                "target": str(skill_root / "agents" / "openai.yaml"),
                "mode": "copy",
            }
        )

    if driver == "antigravity":
        manifest = adapter / "plugin.json"
        if manifest.is_file():
            plan.append(
                {
                    "source": str(manifest),
                    "target": str(target / "plugin.json"),
                    "mode": "copy",
                }
            )
        readme = _find_resource("README.md")
        if readme is not None:
            plan.append(
                {
                    "source": str(readme),
                    "target": str(target / "README.md"),
                    "mode": "copy",
                }
            )
        cfg = adapter / "config.example.json"
        if cfg.is_file():
            plan.append(
                {
                    "source": str(cfg),
                    "target": str(target / "config.example.json"),
                    "mode": "copy",
                }
            )
    elif driver == "claude":
        plugin_manifest = _find_resource(".claude-plugin/plugin.json")
        if plugin_manifest is not None:
            plan.append(
                {
                    "source": str(plugin_manifest),
                    "target": str(target / ".claude-plugin" / "plugin.json"),
                    "mode": "copy",
                }
            )
        commands_dir = _find_resource("commands", expect_dir=True)
        if commands_dir is not None:
            for cmd_file in sorted(commands_dir.glob("*.md")):
                plan.append(
                    {
                        "source": str(cmd_file),
                        "target": str(target / "commands" / cmd_file.name),
                        "mode": "copy",
                    }
                )
        for source in sorted(adapter.iterdir()):
            if not source.is_file():
                continue
            dest_name = "ADAPTER.md" if source.name == "README.md" else source.name
            plan.append(
                {
                    "source": str(source),
                    "target": str(target / dest_name),
                    "mode": "copy",
                }
            )
    return plan


def _cmd_install(args: argparse.Namespace) -> int:
    as_plugin = bool(getattr(args, "plugin", False))
    if as_plugin and args.driver not in _PLUGIN_TARGETS:
        supported = ", ".join(sorted(_PLUGIN_TARGETS))
        return _error(f"--plugin is only supported for drivers: {supported}")

    default_target, adapter_name = _DRIVER_TARGETS[args.driver]
    if as_plugin:
        default_target = _PLUGIN_TARGETS[args.driver]

    target = (
        Path(args.target_dir).expanduser()
        if args.target_dir
        else Path(os.path.expanduser(default_target))
    )
    skill = _find_skill()
    adapter = _find_adapter(adapter_name)
    if skill is None:
        return _error("SKILL.md not found; run from a source checkout or reinstall")
    if adapter is None:
        return _error(f"adapter files not found: {adapter_name}")

    plan = (
        _install_plugin_files(args.driver, target, skill, adapter)
        if as_plugin
        else _install_files(args.driver, target, skill, adapter)
    )

    if not args.dry_run:
        try:
            for item in plan:
                _link_or_copy(
                    Path(item["source"]), Path(item["target"]), item["mode"]
                )
        except OSError as exc:
            return _error(f"install failed: {exc}")

    _print_json(
        {
            "status": "ok",
            "driver": args.driver,
            "mode": "plugin" if as_plugin else "skill",
            "target_dir": str(target),
            "dry_run": bool(args.dry_run),
            "files": plan,
        }
    )
    return 0


def _cmd_worker(args: argparse.Namespace) -> int:
    result = executor.run_worker(args.job)
    _print_json(result)
    return 0


def _cmd_worktree_create(args: argparse.Namespace) -> int:
    try:
        value = create_worktree(args.cwd or Path.cwd(), args.job_id)
    except (OSError, RuntimeError) as exc:
        return _error(f"worktree creation failed: {exc}", exit_code=1)
    _print_json({"status": "ok", **value})
    return 0


def _cmd_worktree_cleanup(args: argparse.Namespace) -> int:
    ok = cleanup_worktree(args.cwd or Path.cwd(), args.path)
    _print_json({"status": "ok" if ok else "error", "path": args.path})
    return 0 if ok else 1


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = _JSONArgumentParser(
        prog="opencode-delegate",
        description=(
            "Bounded, gated, metered delegation to the OpenCode CLI. "
            "All commands emit one JSON line except result --full."
        ),
    )
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("run", help="delegate one task")
    run.add_argument("task", nargs="+", help="task prompt")
    run.add_argument("--model", default=None, help="OpenCode model id")
    run.add_argument("--agent", default=None, help="OpenCode agent name")
    run.add_argument("--session", default=None, help="OpenCode session id")
    run.add_argument(
        "-c",
        "--continue-last",
        action="store_true",
        help="continue the last OpenCode session",
    )
    run.add_argument(
        "--timeout", type=float, default=300.0, help="worker timeout in seconds"
    )
    run.add_argument(
        "--gate",
        default=None,
        help="shell command that must pass after a successful worker exit",
    )
    run.add_argument(
        "--allow-paths",
        action="append",
        default=None,
        help="allowed glob(s); repeat or comma-separate",
    )
    run.add_argument(
        "--deny-paths",
        action="append",
        default=None,
        help="denied glob(s); repeat or comma-separate",
    )
    run.add_argument(
        "--worktree",
        action="store_true",
        help="run in a detached git worktree and clean it up afterwards",
    )
    run.add_argument(
        "--background",
        action="store_true",
        help="enqueue and return immediately",
    )
    run.add_argument(
        "--no-auto",
        action="store_true",
        help="do not auto-detect ./bin/agentctl status as the gate",
    )
    run.add_argument(
        "--max-empty-retries",
        type=int,
        default=1,
        help="empty-stream retry budget (default 1, max 2)",
    )
    run.add_argument(
        "--max-artifact-chars",
        type=int,
        default=executor.DEFAULT_MAX_ARTIFACT_CHARS,
        help="maximum characters in result.md before full-output spill",
    )
    run.add_argument("--driver", default=None, help="driver label for metering")
    run.add_argument(
        "--cwd", default=None, help="working directory (defaults to current)"
    )

    status = subparsers.add_parser("status", help="show one job")
    status.add_argument("job", nargs="?", default=None)

    result = subparsers.add_parser("result", help="show a job artifact")
    result.add_argument("job", nargs="?", default=None)
    result.add_argument(
        "--full", action="store_true", help="print raw full artifact"
    )

    cancel = subparsers.add_parser("cancel", help="cancel one job")
    cancel.add_argument("job", nargs="?", default=None)

    doctor = subparsers.add_parser("doctor", help="check local prerequisites")
    doctor.add_argument("--model", default=None)
    doctor.add_argument("--driver", choices=_DOCTOR_DRIVERS, default="auto")

    install = subparsers.add_parser("install", help="install the driver skill or plugin")
    install.add_argument(
        "--driver",
        required=True,
        choices=["claude", "codex", "gemini", "antigravity"],
    )
    install.add_argument(
        "--plugin",
        action="store_true",
        help="install a full plugin bundle (claude, antigravity)",
    )
    install.add_argument("--target-dir", default=None)
    install.add_argument("--dry-run", action="store_true")

    ledger = subparsers.add_parser("ledger", help="print metering summary")
    ledger.add_argument("--limit", type=int, default=20)

    worker = subparsers.add_parser("__worker", help=argparse.SUPPRESS)
    worker.add_argument("job")

    worktree = subparsers.add_parser("worktree", help=argparse.SUPPRESS)
    worktree_sub = worktree.add_subparsers(dest="worktree_command", required=True)
    worktree_create = worktree_sub.add_parser("create")
    worktree_create.add_argument("job_id")
    worktree_create.add_argument("--cwd", default=None)
    worktree_cleanup = worktree_sub.add_parser("cleanup")
    worktree_cleanup.add_argument("path")
    worktree_cleanup.add_argument("--cwd", default=None)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            return _cmd_run(args)
        if args.command == "status":
            return _cmd_status(args)
        if args.command == "result":
            return _cmd_result(args)
        if args.command == "cancel":
            return _cmd_cancel(args)
        if args.command == "ledger":
            return _cmd_ledger(args)
        if args.command == "doctor":
            return _cmd_doctor(args)
        if args.command == "install":
            return _cmd_install(args)
        if args.command == "__worker":
            return _cmd_worker(args)
        if args.command == "worktree":
            if args.worktree_command == "create":
                return _cmd_worktree_create(args)
            return _cmd_worktree_cleanup(args)
    except KeyboardInterrupt:
        try:
            executor.cancel_job(None)
        except Exception:
            pass
        return _error("interrupted", exit_code=130)
    except Exception as exc:  # Keep the JSON contract even on a bug.
        return _error(f"{type(exc).__name__}: {exc}", exit_code=2)
    return _error(f"unknown command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
