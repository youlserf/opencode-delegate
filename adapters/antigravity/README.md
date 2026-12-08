# Antigravity adapter

Install the universal skill or full plugin bundle:

```bash
opencode-delegate install --driver antigravity           # skill -> ~/.gemini/config/skills/opencode-delegate/
opencode-delegate install --driver antigravity --plugin  # plugin -> ~/.gemini/config/plugins/opencode-delegate/
```

Pass `--target-dir` to override either default location.

## Invocation

Antigravity agents load markdown skills. This one is manual-only and delegates
to a separate OpenCode process:

```bash
opencode-delegate run "Fix the flaky test described in docs/flaky-test.md. Gate: python3 -m unittest tests.test_flaky -v" \
  --gate "python3 -m unittest tests.test_flaky -v" \
  --allow-paths "src/**,tests/**" \
  --worktree
```

## Notes

- `--worktree` keeps experimental edits outside the main tree; the executor
  removes the worktree after the run, while artifacts stay in the state dir.
- Use `--background` for long tasks. `status` defaults to the latest job.
- Keep secrets out of the task string; the worker's environment is inherited.
- A gate failure exits `3` and a scope failure exits `5`. Do not treat either
  as success.

## Config snippet

`config.example.json` is an example fragment for the Antigravity settings file.
It documents environment labels and the explicit-only flag.
