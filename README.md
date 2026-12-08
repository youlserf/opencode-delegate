# opencode-delegate

**Bounded, gated, metered delegation to the OpenCode CLI from any coding agent.**

`opencode-delegate` lets one agent (the orchestrator) hand a self-contained task
to an OpenCode worker without letting the worker poison the orchestrator's
context, bypass verification, escape a path boundary, or recurse forever. It is
pure Python 3.11+ standard library: no runtime dependencies.

```text
orchestrator -> one command -> one JSON line -> bounded artifact
```

## Why naive wrappers fail

Piping raw stdout turns a 40 KB stream into 10 K tokens of noise. Trusting the
worker's summary removes proof. Prompt-level scope is advisory. Infinite
retries hide spend, and killing only the shell leaves orphaned process trees.
This project parses assistant text, runs an explicit gate, diffs against globs,
caps retries, kills process groups, and records every run.

## The six enforced invariants

1. **Depth ceiling.** `OPENCODE_DELEGATE_DEPTH >= 1` is refused with
   `status: "recursion_blocked"` and exit `4`. The child gets `depth + 1`.
2. **Bounded, lossless output.** `result.md` is capped at 12,000 characters by
   default. Longer output is clipped head+tail (~35% / ~65%) with an
   omitted-character marker; the complete text goes to `result.full.md` and is
   never overwritten. Multi-step streams keep only the final assistant step in
   `result.md`, while `result.full.md` remains lossless.
3. **Finite retries.** Only a process that exited with no assistant text is
   retried. Default one retry (`--max-empty-retries`), hard cap two. `attempts`
   is recorded in `job.json` and the ledger.
4. **Hard gates.** Exit `0` with a failing gate is `gate_failed`, exit `3`.
   Gate output is capped at 8,000 characters in `gate.log`.
5. **Hard scope.** The executor snapshots pre-existing dirty files, then checks
   `git status` and `git diff`. Deny rules win; with allow rules, every changed
   file must match. A violation is `scope_violation`, exit `5`.
6. **Metering.** Every run appends one immutable record to
   `$STATE/ledger.jsonl`: job, status, exit, gate, scope, attempts, wall time,
   stream bytes, artifact chars, tokens, steps, tool calls, cost, model, driver.

Timeout and cancellation use the same containment: process groups are
terminated, and a cancellation that wins the race preserves `cancelled`.

## Install

Python 3.11+ and git are the only requirements.

```bash
python3 -m pip install .
opencode-delegate doctor
```

From a checkout: `PYTHONPATH=src python3 -m opencode_delegate.cli doctor`.
Console scripts: `opencode-delegate` and `oc-exec`.

## Quickstart

```bash
opencode-delegate run \
  "Implement the parser described in docs/parser-spec.md and add tests. Verification: python3 -m unittest tests.test_parser -v" \
  --model opencode/default \
  --gate "python3 -m unittest tests.test_parser -v" \
  --allow-paths "src/**,tests/**" \
  --deny-paths "**/*.env,**/secrets/**" \
  --timeout 600
```

The command prints one JSON line and exits with the result's exit code.

```bash
opencode-delegate status            # latest job, same schema as run
opencode-delegate result            # JSON envelope with the artifact text
opencode-delegate result --full     # raw full artifact, no JSON
opencode-delegate ledger --limit 10 # runs, tokens, cost, reduction
```

Background and isolation:

```bash
opencode-delegate run "Profile the import path and write notes/perf.md" --background
opencode-delegate status; opencode-delegate result --full; opencode-delegate cancel
opencode-delegate run "Try the risky refactor" --worktree --gate "pytest -q"
```

Worktrees are created outside the repository with `git worktree add --detach`
and removed after the run. Artifacts stay in the state directory.

## Drivers

The skill is explicit-invocation only: `disable-model-invocation: true` and
`opencode/autoinvoke: false`.

| Driver | Skill / Plugin install | Invoke |
|---|---|---|
| Claude Code | `opencode-delegate install --driver claude [--plugin]` | `/opencode-delegate:run` or CLI |
| Codex CLI | `opencode-delegate install --driver codex` | Mention `opencode-delegate`, or CLI |
| Gemini CLI | `opencode-delegate install --driver gemini` | Mention it explicitly; no auto-invoke |
| Antigravity | `opencode-delegate install --driver antigravity [--plugin]` | Mention it explicitly, or CLI |

Claude Code marketplace: `/plugin marketplace add <owner>/opencode-delegate` then
`/plugin install opencode-delegate@opencode-delegate`. Flags: `--target-dir`,
`--dry-run`. See [`skills/opencode-delegate/references/drivers.md`](skills/opencode-delegate/references/drivers.md) and [`adapters/`](adapters/).

## CLI reference

```text
opencode-delegate run <task> [--model M] [--agent A] [--session S]
                            [-c/--continue-last] [--timeout SECONDS]
                            [--gate COMMAND] [--allow-paths GLOB[,GLOB]]
                            [--deny-paths GLOB[,GLOB]] [--worktree]
                            [--background] [--no-auto]
                            [--max-empty-retries 0..2]
                            [--max-artifact-chars N] [--driver LABEL]
opencode-delegate status [job]
opencode-delegate result [job] [--full]
opencode-delegate cancel [job]
opencode-delegate doctor [--model M] [--driver auto|claude|codex|gemini|antigravity|generic]
opencode-delegate install --driver claude|codex|gemini|antigravity [--plugin] [--target-dir DIR] [--dry-run]
opencode-delegate ledger [--limit N]
```

Defaults: model `OPENCODE_DELEGATE_MODEL` or `opencode/default`; binary
`OPENCODE_DELEGATE_BIN` or `opencode`; timeout `300`; `result.md` cap `12,000`;
empty retries `1` (max `2`). When `--gate` is omitted and `./bin/agentctl` is
executable, the gate is `./bin/agentctl status`; pass `--no-auto` to disable it.
Full flags, environment, statuses, and exit codes:
[`skills/opencode-delegate/references/cli-reference.md`](skills/opencode-delegate/references/cli-reference.md).

## State layout

Resolution order: `OPENCODE_DELEGATE_STATE`, `OC_EXEC_STATE`,
`$XDG_STATE_HOME/opencode-delegate`, then `~/.local/state/opencode-delegate`.

```text
$STATE/
  ledger.jsonl                 # append-only metering
  jobs/<job-id>/
    job.json                   # public result, schema-valid
    spec.json                  # exact run specification (local only)
    stream.jsonl               # final worker stream
    stream.<n>.jsonl           # per-attempt partial streams
    stderr.log
    gate.log                   # bounded to 8,000 chars
    result.md                  # bounded final-step artifact
    result.full.md             # lossless text when compact or truncated
    runtime.json               # pid/pgid used for cancellation
    cancel.flag                # cancellation marker
    worker.log                 # background worker output
```

## Result schema

[`schemas/job-result.schema.json`](schemas/job-result.schema.json) is strict
JSON Schema draft 2020-12 (`additionalProperties: false`) for `run` and `status`.

```json
{"artifact_chars":412,"attempts":1,"cost":0.0021,"diff_summary":{"deletions":2,"files_changed":2,"insertions":31},"driver":"opencode","exit":0,"gate":{"exit_code":0,"log_path":"~/.local/state/opencode-delegate/jobs/20261204T101500-a1b2c3/gate.log","status":"pass"},"job":"20261204T101500-a1b2c3","message":null,"model":"opencode/default","result_full_path":null,"result_path":"~/.local/state/opencode-delegate/jobs/20261204T101500-a1b2c3/result.md","scope":{"changed_files":["src/parser.py","tests/test_parser.py"],"ok":true,"violations":[]},"status":"ok","steps":3,"stream_bytes":9812,"tokens":{"cached":0,"input":1200,"output":340,"reasoning":80},"tool_calls":4,"truncated":false,"wall_seconds":12.4}
```

`result` emits a smaller envelope (`job`, `status`, `truncated`, `result_path`,
`result_full_path`, `text`); `result --full` is the only non-JSON output.
`diff_summary` comes from `git diff --numstat` (staged and unstaged) and is all
zeros outside a git repository.

Statuses and exit codes (`ok` 0, `failed`, `timeout` 124, `cancelled` 130,
`gate_failed` 3, `scope_violation` 5, `recursion_blocked` 4, `error` 2) are
documented in [`skills/opencode-delegate/references/cli-reference.md`](skills/opencode-delegate/references/cli-reference.md).

## Token savings benchmark

[`benchmarks/token_savings.py`](benchmarks/token_savings.py) reports both the
skill-load footprint (`skills/opencode-delegate/SKILL.md` and its references) and runtime
orchestrator savings from a deterministic multi-step stream.

```bash
PYTHONPATH=src python3 benchmarks/token_savings.py
```

It requires no network and no third-party package. The runtime side builds a
multi-step stream, parses it with the production parser, runs the production
artifact builder, and compares the raw JSONL, assistant transcript, compact
artifact, and one-line JSON envelope.

## Security and trust model

- **The gate is trusted code.** It is an explicit user command and the only
  place this project uses `shell=True`. Never put model output in `--gate`.
- **Scope is a post-condition, not a sandbox.** It detects out-of-bounds edits
  after the fact. Use `--worktree` and OS-level isolation for untrusted workers.
- **Secrets are inherited.** The worker receives the parent environment. Keep
  credentials out of task strings and the worker environment where possible.
- **Artifacts are untrusted input.** A passing gate proves the command passed,
  not that the design is correct. Read the artifact before accepting the work.
- **The ledger is local metering, not billing.** Tokens come from the stream
  when available; reduction estimates use `ceil(bytes / 4)`.

## Development

```bash
python3 -m unittest discover -s tests -v   # no PYTHONPATH or install needed
PYTHONPATH=src python3 benchmarks/token_savings.py
```

The test suite uses `tests/fake_opencode.py` for success, empty-then-success,
always-empty, huge output, timeout, failure, forbidden write, telemetry,
multi-step, and cancellation races. Layout: `src/opencode_delegate/`,
`schemas/`, `skills/`, `agents/`, `evals/`, `adapters/`, `benchmarks/`, `tests/`, `work/`.

## Design notes

- JSONL appends survive crashes; `job.json` is public and schema-valid while
  `spec.json` keeps local run parameters unprinted.
- Process groups kill spawned watchers. Cancel beats timeout; `cancel.flag` and
  a per-job `flock` make the race deterministic.

## License

MIT. See [`LICENSE`](LICENSE).
