---
id: 001-token-efficiency-and-polish
title: Maximize token efficiency (SKILL.md, artifacts, JSON contract) and polish for public release
status: done
owner: Antigravity
updated_at: 2026-12-08T14:06:00Z
---

## Outcome and scope

- User outcome: Make `opencode-delegate` measurably more token-efficient (both in skill prompt footprint and runtime orchestrator payload) and tighten code/docs for a public 10/10 Anthropic/OpenAI-grade open-source release.
- In scope:
  - Compress `skill/SKILL.md` using progressive disclosure (`152` lines / `~1,658` tokens → target `<= 70` lines / `<= 650` tokens), moving secondary reference detail into `skill/references/`.
  - Upgrade artifact truncation in `src/opencode_delegate/executor.py` from prefix-only slicing to **head + tail clipping** (preserving final test/verification summaries at the end of long runs while still writing lossless `result.full.md`).
  - Enrich the 1-line JSON output (and `schemas/job-result.schema.json`) with compact `diff_summary` (`files_changed`, `insertions`, `deletions`) so the orchestrator avoids an extra `git diff --stat` turn.
  - Tighten `README.md` (`342` lines / `~3,703` tokens → target `<= 220` lines) and audit `src/opencode_delegate/cli.py` for unnecessary verbosity without dropping any invariant or CLI flag.
  - Expand `benchmarks/token_savings.py` to measure both **skill-load overhead** and **runtime orchestrator savings** before/after.
- Out of scope:
  - Breaking any of the 6 enforced invariants (recursion ceiling, lossless `result.full.md`, empty-stream retry cap, gate exit `3` + `gate.log`, scope exit `5` + worktree, append-only ledger).
  - Adding external runtime dependencies (must remain Python 3.11+ pure stdlib).
  - Pushing to remote GitHub without explicit user approval.
- Dependencies: None (standalone stdlib package; consumed as optional worker backend by sibling repo `loop-designer`).

## Acceptance and evidence

- [x] `skill/SKILL.md` is `<= 70` lines (`<= 650` estimated tokens) with progressive disclosure to `skill/references/`, and preserves `disable-model-invocation: true` + `opencode/autoinvoke: false`. (`63` lines / `650` est tokens, `-60.8%` vs baseline.)
- [x] Head+tail truncation preserves final summary lines in `result.md` while keeping full lossless output in `result.full.md` (covered by unit test).
- [x] 1-line JSON includes compact diff stats (`diff_summary`) and full stream telemetry (`tokens.reasoning`, `steps`, `tool_calls`), validates strictly against `schemas/job-result.schema.json`, and persists partial telemetry on `SIGTERM`/timeout.
- [x] `doctor` probes `opencode models` and warns when the selected model is unlisted.
- [x] All checks pass:
  - `python3 -m unittest discover -s tests -v` (`41/41` passing in `3.35s`, including plugin/packaging manifest contract checks)
  - `python3 -m pip wheel --no-deps --no-build-isolation` builds cleanly with `.claude-plugin/`, `commands/`, `adapters/antigravity/plugin.json`, and `skill/references/cli-reference.md` bundled
  - `PYTHONPATH=src python3 benchmarks/token_savings.py` (`650` skill tokens `-60.8%`; delegated runtime context `267` tokens `-97.2%` vs raw stream)
  - `python3 -m compileall -q src tests benchmarks`
  - Zero personal paths or private references across tracked files (`PRIVACY_OK`).
- Not covered by these checks: Live end-to-end call against a paid remote OpenCode model (tests use deterministic `tests/fake_opencode.py`).

## Plan

- Measured baseline (2026-12-04, commit `5bdaa71`):
  - `AGENTS.md`: `16` lines | `421` bytes | `~106` tokens
  - `skill/SKILL.md`: `152` lines | `6,629` bytes | `~1,658` tokens
  - `skill/references/drivers.md`: `105` lines | `3,328` bytes | `~832` tokens
  - `README.md`: `342` lines | `14,810` bytes | `~3,703` tokens
  - `schemas/job-result.schema.json`: `133` lines | `2,843` bytes | `~711` tokens
  - `src/`: `9` files | `80,604` bytes | `~20,151` tokens
  - `adapters/`: `8` files | `5,824` bytes | `~1,456` tokens
  - `tests/`: `6` files | `35,088` bytes | `~8,772` tokens (`33/33` passing in `2.48s`)
  - Benchmark baseline: Raw JSONL stream `9,440` tokens → Bounded artifact `2,993` tokens (`68.3%` cut), 1-line JSON `138` tokens (`98.5%` cut), Delegated context `3,131` tokens (`66.8%` cut).
- Affected paths:
  - `skill/SKILL.md`, `skill/references/`
  - `src/opencode_delegate/executor.py`, `src/opencode_delegate/scope.py`, `src/opencode_delegate/cli.py`
  - `schemas/job-result.schema.json`
  - `benchmarks/token_savings.py`
  - `tests/test_executor.py`, `tests/test_cli_contract.py`
  - `README.md`
- Implementation steps:
  1. Refactor `skill/SKILL.md` into a crisp `<= 70`-line contract; move driver/setup/command details into `skill/references/`.
  2. Implement head+tail artifact clipping in `executor.py` (e.g., 35% head + 65% tail with explicit omitted-chars marker and `result.full.md` path) and add unit tests verifying tail preservation.
  3. Add compact `diff_summary` (`files`, `insertions`, `deletions`) to `scope.py` / `executor.py` and update `schemas/job-result.schema.json` + contract tests.
  4. Tighten `README.md` and `adapters/` for scanability and low token overhead.
  5. Update `benchmarks/token_savings.py` to report skill-load + runtime savings, run full verification, and commit cleanly.
- Risks or unresolved decisions:
  - Keep CLI flags (`run`, `--allow-paths`, `--deny-paths`, `--driver`, `--timeout`) and JSON keys (`cost`, `result_path`, `status`, `exit`) backward-compatible because `loop-designer`'s `opencode-delegate` worker backend depends on them.
- Rejected approaches and reasons, when material:
  - Dropping `result.full.md` to save disk space: rejected because truncated-only artifacts lose failure evidence during debugging.

## Current handoff

- Agent/tool and UTC time: Antigravity / 2026-12-08T13:46:00Z
- Repository identity: `opencode-delegate` (no Git remote configured yet)
- Branch/worktree and HEAD commit: `master` @ `7936033` (updated with plugin/packaging release prep)
- Handoff reach: `committed-local`
- Recipient access check: local repository checkout; no remote push yet (`git remote -v` empty).
- Evidence reach: `committed-local` (`tests/`, `benchmarks/token_savings.py`, `schemas/job-result.schema.json`, `.claude-plugin/`, `commands/`, `adapters/antigravity/plugin.json`).
- Uncommitted paths: none once this work item is committed.
- Changed paths: `.claude-plugin/`, `commands/`, `adapters/antigravity/plugin.json`, `pyproject.toml`, `MANIFEST.in`, `src/opencode_delegate/cli.py`, `skill/references/drivers.md`, `README.md`, `tests/test_cli_contract.py`.
- Checks and durable visual evidence:
  - `python3 -m unittest discover -s tests -v` → `41/41 OK (3.35s)`
  - `PYTHONPATH=src python3 benchmarks/token_savings.py` → `60.8%` skill reduction / `97.2%` delegated context reduction / `98.1%` 1-line JSON reduction
  - `pip wheel` → bundles `.claude-plugin/`, `commands/`, `adapters/antigravity/plugin.json`, `cli-reference.md` (`PRIVACY_OK`).
- Claim provenance and probe limits: `VERIFIED(unittest + wheel + benchmark + privacy grep, 2026-12-08)`. Real OpenCode model API calls not exercised in unit tests (`fake_opencode.py` used).
- Decisions: Python 3.11+ pure stdlib only; hybrid CLI+Skill+thin Plugin (`.claude-plugin/` + `commands/` + Antigravity `plugin.json`) with zero MCP tool-schema tax; MIT license; zero personal paths.
- Blockers: None.
- Next concrete action: Add GitHub remote (`git remote add origin ...`) and push once user approves public release.

## Next action

Publish `opencode-delegate` (and `loop-designer`) to GitHub when user approves remote creation.
