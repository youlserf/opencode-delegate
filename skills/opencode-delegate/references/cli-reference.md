# CLI reference

One command, one JSON line. `result --full` is the only non-JSON output.

## Task shape

Give the worker the goal and repository-relative paths, the exact verification
command, constraints and forbidden paths, and the expected output format.

```text
Add --json to scripts/report.py; keep stdout single-line JSON, preserve behavior
without the flag, add tests. Verification: python3 -m unittest tests.test_report -v
```

## Commands

| Command | Purpose |
|---|---|
| `opencode-delegate run <task> [flags]` | Execute one delegated task. |
| `opencode-delegate status [job]` | Return the job result JSON (latest by default). |
| `opencode-delegate result [job] [--full]` | Artifact JSON, or raw full text with `--full`. |
| `opencode-delegate cancel [job]` | Cancel a running job. Terminal states are preserved. |
| `opencode-delegate ledger [--limit N]` | Runs, attempts, steps, tool calls, tokens, cost, reduction. |
| `opencode-delegate doctor` | Check Python, git, OpenCode, model listing, state, driver, skill. |
| `opencode-delegate install --driver <name> [--dry-run]` | Install this skill into a driver. |

## `run` flags

`--model`, `--agent`, `--session`, `-c/--continue-last`, `--timeout`,
`--gate`, `--allow-paths`, `--deny-paths`, `--worktree`, `--background`,
`--no-auto`, `--max-empty-retries`, `--max-artifact-chars`, `--driver`,
`--cwd`.

Defaults: model `opencode/default`, binary `opencode`, timeout `300`, artifact
cap `12,000` characters, empty retries `1` (max `2`). Environment:
`OPENCODE_DELEGATE_BIN`, `OPENCODE_DELEGATE_MODEL`, `OPENCODE_DELEGATE_DRIVER`,
`OPENCODE_DELEGATE_STATE`, `OC_EXEC_STATE`, `OPENCODE_DELEGATE_DEPTH`.

When `--gate` is omitted and `./bin/agentctl` is executable, the gate is
`./bin/agentctl status`. Pass `--no-auto` to disable that.

## Result JSON

```json
{"artifact_chars":412,"attempts":1,"cost":0.0021,"diff_summary":{"deletions":2,"files_changed":2,"insertions":31},"driver":"opencode","exit":0,"gate":{"exit_code":0,"log_path":"/…/gate.log","status":"pass"},"job":"20261204T101500-a1b2c3","model":"opencode/default","result_full_path":null,"result_path":"/…/result.md","scope":{"changed_files":["src/parser.py","tests/test_parser.py"],"ok":true,"violations":[]},"status":"ok","steps":3,"stream_bytes":9812,"tokens":{"cached":0,"input":1200,"output":340,"reasoning":80},"tool_calls":4,"truncated":false,"wall_seconds":12.4}
```

`run` and `status` emit the same key set; the strict schema is
`schemas/job-result.schema.json`. `result` emits only `job`, `status`,
`truncated`, `result_path`, `result_full_path`, and `text`.

## Status and exit codes

| Status | Exit | Meaning |
|---|---:|---|
| `ok` | 0 | Worker exited 0, gate passed, scope clean |
| `failed` | worker code or 1 | Worker failed or produced no assistant text |
| `timeout` | 124 | Process group terminated after timeout |
| `cancelled` | 130 | Cancellation won the race |
| `gate_failed` | 3 | Worker succeeded, gate did not |
| `scope_violation` | 5 | Denied or out-of-scope change |
| `recursion_blocked` | 4 | Nested delegation refused |
| `error` | 2 | Local setup or environment error |

## Artifacts and state

```text
$STATE/
  ledger.jsonl                 # append-only metering
  jobs/<job-id>/
    job.json                   # public, schema-valid result
    spec.json                  # exact run specification (local only)
    stream.jsonl               # final worker stream
    stream.<n>.jsonl           # per-attempt partial streams
    stderr.log, gate.log       # bounded logs
    result.md                  # final step, head+tail clipped
    result.full.md             # lossless transcript when compact/clipped
    runtime.json, cancel.flag  # cancellation plumbing
```

`result.md` keeps the final assistant step (or the whole transcript for one
step). When clipped, it keeps ~35% head and ~65% tail with an omitted-character
marker; read `result_full_path` for the lossless text.

## Telemetry

`tokens` reports `input`, `output`, `cached`, and `reasoning`. `steps` counts
`step_finish` events; `tool_calls` counts tool-use parts. `diff_summary` is
`git diff --numstat` across staged and unstaged changes (`0`s outside git).
