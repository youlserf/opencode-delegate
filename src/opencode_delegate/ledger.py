"""Append-only run metering.

The ledger is deliberately JSONL and never rewritten.  One line is one run, so
a crashed orchestrator cannot corrupt history and a reviewer can ``tail`` the
file without a database.
"""

from __future__ import annotations

import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

__all__ = [
    "LEDGER_FILENAME",
    "append_ledger",
    "ledger_entries",
    "summarize_ledger",
]

LEDGER_FILENAME = "ledger.jsonl"

_ENTRY_FIELDS = (
    "job",
    "status",
    "exit",
    "gate",
    "scope_ok",
    "attempts",
    "wall_seconds",
    "stream_bytes",
    "artifact_chars",
    "tokens",
    "steps",
    "tool_calls",
    "cost",
    "model",
    "driver",
)


def _ledger_path(state_root: str | os.PathLike[str]) -> Path:
    return Path(state_root) / LEDGER_FILENAME


def append_ledger(
    state_root: str | os.PathLike[str], entry: dict[str, Any]
) -> dict[str, Any]:
    """Append one immutable metering record and return the normalised entry."""
    record: dict[str, Any] = {}
    for field in _ENTRY_FIELDS:
        value = entry.get(field)
        if field == "tokens":
            tokens = value if isinstance(value, dict) else {}
            value = {
                "input": int(tokens.get("input", 0) or 0),
                "output": int(tokens.get("output", 0) or 0),
                "cached": int(tokens.get("cached", 0) or 0),
                "reasoning": int(tokens.get("reasoning", 0) or 0),
            }
        elif field in {
            "exit",
            "attempts",
            "stream_bytes",
            "artifact_chars",
            "steps",
            "tool_calls",
        }:
            value = int(value or 0)
        elif field == "cost":
            value = float(value or 0.0)
        elif field == "wall_seconds":
            value = round(float(value or 0.0), 3)
        elif field == "scope_ok":
            value = bool(value)
        elif field == "gate":
            value = str(value or "skipped")
        elif field in {"job", "status", "model", "driver"}:
            value = str(value or "")
        record[field] = value

    record["ts"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    path = _ledger_path(state_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())
    return record


def ledger_entries(
    state_root: str | os.PathLike[str], limit: int | None = None
) -> list[dict[str, Any]]:
    """Read valid ledger entries, newest last.  Corrupt lines are skipped."""
    path = _ledger_path(state_root)
    entries: list[dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    value = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if isinstance(value, dict):
                    entries.append(value)
    except OSError:
        return []

    if limit is not None and limit >= 0:
        entries = entries[-limit:] if limit else []
    return entries


def _estimate_tokens(char_count: int) -> int:
    return int(math.ceil(char_count / 4)) if char_count else 0


def summarize_ledger(
    state_root: str | os.PathLike[str], limit: int | None = None
) -> dict[str, Any]:
    """Aggregate ledger entries into a deterministic summary."""
    entries = ledger_entries(state_root, limit=limit)
    statuses: dict[str, int] = {}
    tokens = {"input": 0, "output": 0, "cached": 0, "reasoning": 0}
    cost = 0.0
    wall_seconds = 0.0
    stream_bytes = 0
    artifact_chars = 0
    attempts = 0
    steps = 0
    tool_calls = 0

    for entry in entries:
        status = str(entry.get("status", "unknown"))
        statuses[status] = statuses.get(status, 0) + 1
        entry_tokens = entry.get("tokens")
        if isinstance(entry_tokens, dict):
            for key in tokens:
                try:
                    tokens[key] += int(entry_tokens.get(key, 0) or 0)
                except (TypeError, ValueError):
                    pass
        try:
            cost += float(entry.get("cost", 0) or 0)
        except (TypeError, ValueError):
            pass
        try:
            wall_seconds += float(entry.get("wall_seconds", 0) or 0)
        except (TypeError, ValueError):
            pass
        try:
            stream_bytes += int(entry.get("stream_bytes", 0) or 0)
        except (TypeError, ValueError):
            pass
        try:
            artifact_chars += int(entry.get("artifact_chars", 0) or 0)
        except (TypeError, ValueError):
            pass
        try:
            attempts += int(entry.get("attempts", 0) or 0)
        except (TypeError, ValueError):
            pass
        try:
            steps += int(entry.get("steps", 0) or 0)
        except (TypeError, ValueError):
            pass
        try:
            tool_calls += int(entry.get("tool_calls", 0) or 0)
        except (TypeError, ValueError):
            pass

    raw_tokens = _estimate_tokens(stream_bytes)
    artifact_tokens = _estimate_tokens(artifact_chars)
    context_tokens = artifact_tokens
    reduction_pct = (
        round((1 - (context_tokens / raw_tokens)) * 100, 2) if raw_tokens else 0.0
    )
    char_reduction_pct = (
        round((1 - (artifact_chars / stream_bytes)) * 100, 2)
        if stream_bytes
        else 0.0
    )

    return {
        "runs": len(entries),
        "limit": limit,
        "statuses": dict(sorted(statuses.items())),
        "attempts": attempts,
        "wall_seconds": round(wall_seconds, 3),
        "stream_bytes": stream_bytes,
        "artifact_chars": artifact_chars,
        "steps": steps,
        "tool_calls": tool_calls,
        "tokens": {
            "input": tokens["input"],
            "output": tokens["output"],
            "cached": tokens["cached"],
            "reasoning": tokens["reasoning"],
            "total": tokens["input"] + tokens["output"],
        },
        "cost": round(cost, 9),
        "raw_stream_tokens_estimate": raw_tokens,
        "artifact_tokens_estimate": artifact_tokens,
        "token_reduction_pct": reduction_pct,
        "char_reduction_pct": char_reduction_pct,
    }
