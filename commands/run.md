---
description: Delegate a bounded, gated, scoped task to an isolated OpenCode worker.
argument-hint: "<task> [--gate CMD] [--allow-paths GLOBS] [--worktree]"
allowed-tools: Bash(opencode-delegate:*), Bash(oc-exec:*), Read
disable-model-invocation: true
---

Delegate the user's request cleanly using `opencode-delegate run`:

1. Read `opencode-delegate` skill contract (`skills/opencode-delegate/SKILL.md`) if not already loaded.
2. Require a clear repository-relative scope (`--allow-paths` / `--deny-paths`), a trusted verification `--gate`, and `--worktree` if concurrent/risky edits are possible.
3. Execute `opencode-delegate run ...` and parse the single-line JSON output (`status`, `gate`, `scope`, `diff_summary`, `result_path`).
4. Read `result_path` (or `result_full_path` if `truncated: true`) before accepting; never guess missing output.

Arguments: $ARGUMENTS
