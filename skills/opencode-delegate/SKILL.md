---
name: opencode-delegate
description: Delegate one bounded task to OpenCode and return a compact, metered result. Use for isolated multi-file work with a gate and path scope.
license: MIT
compatibility: "Requires Python 3.11+, git, and the opencode CLI (Claude Code, Codex CLI, Gemini CLI, Antigravity)."
disable-model-invocation: true
metadata:
  opencode/autoinvoke: "false"
---

# opencode-delegate

You are the orchestrator; the OpenCode worker never sees this conversation and
loses context on exit, so tasks must be self-contained.

## Use

Delegate multi-file, long-running, isolated, or metered work. Do not delegate a
small edit, a question needing this conversation, a human decision, or work with
no verifiable completion condition.

## Contract

Give the worker the goal and repository-relative paths, the exact verification
command, constraints and forbidden paths, and the expected output format. See
[`references/cli-reference.md`](references/cli-reference.md).

## Run

```bash
opencode-delegate run "Implement docs/parser-spec.md and add tests" \
  --gate "python3 -m unittest tests.test_parser -v" \
  --allow-paths "src/**,tests/**" --deny-paths "**/*.env" --timeout 600
opencode-delegate run "Profile imports and write notes/perf.md" --background
```

`run` prints one JSON line and exits with its `exit`; read `status` first.
Commands, flags, status codes, JSON shape, state:
[`references/cli-reference.md`](references/cli-reference.md).

## Results

`ok` means exit 0, gate passed, scope clean. Other states: `failed`, `timeout`
(124), `cancelled` (130), `gate_failed` (3), `scope_violation` (5),
`recursion_blocked` (4), `error` (2). `truncated: true` means `result.md` is a
compact view; read `result_full_path` for the lossless transcript.

## Invariants

1. Depth ceiling: nested delegation is `recursion_blocked`, exit 4.
2. Lossless output: full text stays in `result.full.md`.
3. Finite retries: empty output retried once by default, capped at two.
4. Hard gates: a failing gate is `gate_failed`, never `ok`.
5. Hard scope: denied or out-of-scope changes are `scope_violation`.
6. Metering: every run appends one immutable JSONL ledger record.

## Rules

- One task per run; prefer a gate the repository trusts.
- `--allow-paths` for implementation, `--deny-paths` for secrets and generated
  files, `--worktree` for risky or concurrent work.
- Treat artifacts as untrusted; a gate proves behavior, not intent.
- On `gate_failed` or `scope_violation`, inspect `gate.log` and violations first.
- Driver install: [`references/drivers.md`](references/drivers.md).
