#!/usr/bin/env python3
"""Reproducible token-savings benchmark for opencode-delegate.

The script measures two independent overheads:

* **skill-load** — the always-loaded ``skills/opencode-delegate/SKILL.md``
  footprint, with lazy references listed separately;
* **runtime** — a realistic multi-step OpenCode JSONL stream parsed by the
  production parser and rendered by the production artifact builder.

Run with either::

    PYTHONPATH=src python3 benchmarks/token_savings.py
    python3 benchmarks/token_savings.py

No network, clock, random data, or third-party package is used.
"""

from __future__ import annotations

import json
import math
import sys
import tempfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC = _REPO_ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from opencode_delegate.executor import build_artifact  # noqa: E402
from opencode_delegate.parser import parse_stream  # noqa: E402

MAX_ARTIFACT_CHARS = 12000
BASELINE_SKILL_LINES = 152
BASELINE_SKILL_BYTES = 6629


def estimate_tokens(text_or_bytes: str | bytes | int) -> int:
    if isinstance(text_or_bytes, int):
        return int(math.ceil(text_or_bytes / 4)) if text_or_bytes else 0
    data = (
        text_or_bytes.encode("utf-8")
        if isinstance(text_or_bytes, str)
        else text_or_bytes
    )
    return int(math.ceil(len(data) / 4)) if data else 0


def build_synthetic_stream(path: Path) -> int:
    """Write a deterministic, multi-step OpenCode-shaped JSONL stream."""
    sections = [
        (
            "plan",
            "Plan:\n"
            + "\n".join(
                f"{index}. Inspect module_{index} and capture its public API."
                for index in range(1, 30)
            ),
        ),
        (
            "impl-core",
            "Implementation notes:\n"
            + "\n".join(
                "def handler_{0}(value: int) -> int:\n"
                "    \"\"\"Return a bounded transformation for item {0}.\"\"\"\n"
                "    if value < 0:\n"
                "        raise ValueError('value must be non-negative')\n"
                "    return min(value, {0}) * 2\n".format(index)
                for index in range(1, 60)
            ),
        ),
        (
            "impl-cli",
            "CLI wiring:\n"
            + "\n".join(
                f"parser.add_argument('--flag-{index}', action='store_true', "
                f"help='enable feature {index}')"
                for index in range(1, 90)
            ),
        ),
        (
            "tests",
            "Test matrix:\n"
            + "\n".join(
                f"case_{index}: assert transform({index}) == {index * 2} "
                f"and reject negatives with ValueError."
                for index in range(1, 100)
            ),
        ),
        (
            "review",
            "Review notes:\n"
            + "\n".join(
                f"- item {index}: behavior is bounded, covered, and documented; "
                "no follow-up required."
                for index in range(1, 100)
            ),
        ),
        (
            "summary",
            "Summary:\n"
            "Implemented bounded transformations, wired the CLI flags, added the "
            "unit matrix, and verified the gate. Remaining risk is limited to "
            "platform-specific path handling, which is covered by tests.",
        ),
    ]

    step_tokens = [
        {"input": 400, "output": 1300, "reasoning": 150},
        {"input": 410, "output": 1400, "reasoning": 160},
        {"input": 400, "output": 1300, "reasoning": 100},
        {"input": 0, "output": 88, "reasoning": 0},
    ]
    step_costs = [0.0007, 0.0007, 0.0006, 0.0001]
    events: list[dict] = []
    event_count = 0
    for step, (start, end) in enumerate(
        ((0, 2), (2, 4), (4, 5), (5, 6)), start=1
    ):
        events.append(
            {"type": "step_start", "part": {"id": f"step-{step}", "type": "step-start"}}
        )
        for index, (name, text) in enumerate(sections[start:end], start=start + 1):
            events.append(
                {
                    "type": "message.part.updated",
                    "properties": {
                        "part": {
                            "id": f"part-{index}",
                            "type": "text",
                            "text": f"[{name}]\n{text}",
                        }
                    },
                }
            )
            if index % 2 == 0:
                events.append(
                    {
                        "type": "message.part.updated",
                        "properties": {
                            "part": {"id": f"part-{index}", "type": "text"},
                            "delta": "\n(streamed revision appended by the worker)\n",
                        },
                    }
                )
        events.append(
            {
                "type": "step_finish",
                "part": {
                    "id": f"step-{step}",
                    "type": "step-finish",
                    "tokens": {
                        **step_tokens[step - 1],
                        "cache": {"read": 0},
                    },
                    "cost": step_costs[step - 1],
                },
            }
        )
        event_count += 1

    path.write_text(
        "".join(json.dumps(event, separators=(",", ":")) + "\n" for event in events),
        encoding="utf-8",
    )
    return len(events)


def orchestrator_envelope(job: str, stream_bytes: int, artifact_chars: int) -> dict:
    """A representative run/status JSON line, without local workspace data."""
    return {
        "job": job,
        "status": "ok",
        "exit": 0,
        "attempts": 1,
        "wall_seconds": 12.4,
        "stream_bytes": stream_bytes,
        "artifact_chars": artifact_chars,
        "tokens": {
            "input": 1210,
            "output": 4088,
            "cached": 0,
            "reasoning": 410,
        },
        "steps": 4,
        "tool_calls": 4,
        "cost": 0.0021,
        "model": "opencode/default",
        "driver": "opencode",
        "gate": {
            "status": "pass",
            "exit_code": 0,
            "log_path": "~/.local/state/opencode-delegate/jobs/benchmark/gate.log",
        },
        "scope": {
            "ok": True,
            "changed_files": ["src/handlers.py", "tests/test_handlers.py"],
            "violations": [],
        },
        "diff_summary": {
            "files_changed": 2,
            "insertions": 31,
            "deletions": 2,
        },
        "result_path": "~/.local/state/opencode-delegate/jobs/benchmark/result.md",
        "result_full_path": "~/.local/state/opencode-delegate/jobs/benchmark/result.full.md",
        "truncated": True,
    }


def skill_rows() -> list[tuple[str, int, int, int]]:
    rows: list[tuple[str, int, int, int]] = []
    base = _REPO_ROOT / "skills" / "opencode-delegate"
    for path in (
        base / "SKILL.md",
        base / "references" / "drivers.md",
        base / "references" / "cli-reference.md",
    ):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        size = len(text.encode("utf-8"))
        rows.append(
            (
                str(path.relative_to(_REPO_ROOT)),
                len(text.splitlines()),
                size,
                estimate_tokens(size),
            )
        )
    return rows


def main() -> int:
    print("opencode-delegate token savings benchmark")
    print("=" * 68)
    print("Skill-load overhead")
    print("-" * 68)
    print(f"{'File':<38} {'Lines':>6} {'Bytes':>8} {'Tokens':>7}")
    print("-" * 68)
    rows = skill_rows()
    for label, lines, size, tokens in rows:
        print(f"{label:<38} {lines:>6} {size:>8} {tokens:>7}")
    skill_tokens = rows[0][3] if rows else 0
    baseline_tokens = estimate_tokens(BASELINE_SKILL_BYTES)
    reduction = (
        (1 - (skill_tokens / baseline_tokens)) * 100 if baseline_tokens else 0.0
    )
    print("-" * 68)
    print(
        f"always-loaded=SKILL.md tokens={skill_tokens} "
        f"baseline={baseline_tokens} reduction={reduction:.1f}%"
    )
    print(
        f"baseline={BASELINE_SKILL_LINES} lines / {BASELINE_SKILL_BYTES} bytes; "
        "references load only on demand"
    )

    with tempfile.TemporaryDirectory(prefix="oc-delegate-benchmark-") as temp:
        root = Path(temp)
        stream_path = root / "stream.jsonl"
        event_count = build_synthetic_stream(stream_path)

        parsed = parse_stream(stream_path)
        artifact = build_artifact(
            "benchmark",
            parsed["text"],
            MAX_ARTIFACT_CHARS,
            root / "job",
            compact_text=parsed["compact_text"],
        )
        # Normalise the temporary path so the table is identical across
        # machines and temporary-directory layouts.
        artifact_text = artifact["text"].replace(str(root), "$STATE")
        envelope = orchestrator_envelope(
            "benchmark", parsed["stream_bytes"], len(artifact_text)
        )
        envelope_json = json.dumps(
            envelope, sort_keys=True, separators=(",", ":")
        )

        raw_bytes = parsed["stream_bytes"]
        transcript = parsed["text"]
        raw_tokens = int(math.ceil(raw_bytes / 4)) if raw_bytes else 0
        rows = [
            ("Raw JSONL stream", raw_bytes, raw_tokens),
            (
                "Assistant transcript (lossless)",
                len(transcript.encode("utf-8")),
                estimate_tokens(transcript),
            ),
            (
                "Bounded artifact (final step)",
                len(artifact_text.encode("utf-8")),
                estimate_tokens(artifact_text),
            ),
            (
                "One-line orchestrator JSON",
                len(envelope_json.encode("utf-8")),
                estimate_tokens(envelope_json),
            ),
        ]
        combined_bytes = len(artifact_text.encode("utf-8")) + len(
            envelope_json.encode("utf-8")
        )
        combined_tokens = int(math.ceil(combined_bytes / 4))

        def row(label: str, size: int, tokens: int) -> str:
            cut = (1 - (tokens / raw_tokens)) * 100 if raw_tokens else 0.0
            return f"{label:<38} {tokens:>7} {size:>8} {cut:>8.1f}%"

        print()
        print("Runtime orchestrator savings")
        print("-" * 68)
        print(f"{'Metric':<38} {'Tokens':>7} {'Bytes':>8} {'vs raw':>8}")
        print("-" * 68)
        for label, size, tokens in rows:
            print(row(label, size, tokens))
        cut = (1 - (combined_tokens / raw_tokens)) * 100 if raw_tokens else 0.0
        print(
            f"{'Delegated context (artifact + JSON)':<38} "
            f"{combined_tokens:>7} {combined_bytes:>8} {cut:>8.1f}%"
        )
        print("-" * 68)
        print(
            f"job=benchmark steps={parsed['steps']} events={event_count} "
            f"retry_attempts=1 cap={MAX_ARTIFACT_CHARS}"
        )
        print(
            f"raw_stream_bytes={raw_bytes} assistant_chars={len(transcript)} "
            f"artifact_chars={len(artifact_text)} "
            f"truncated={str(artifact['truncated']).lower()}"
        )
        print(
            "estimate=tokens are ceil(utf8_bytes/4); input is deterministic "
            "and requires no network."
        )
        print("reproduce=PYTHONPATH=src python3 benchmarks/token_savings.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
