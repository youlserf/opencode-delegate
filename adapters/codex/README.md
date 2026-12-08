# Codex CLI adapter

Install the universal skill:

```bash
opencode-delegate install --driver codex
```

Default target: `~/.codex/skills/opencode-delegate/`.

## Invocation

Codex reads repository `AGENTS.md` files directly. This skill complements that
by delegating a bounded task to OpenCode:

```bash
opencode-delegate run "Implement the retry policy in docs/retries.md and add tests. Gate: python3 -m unittest tests.test_retry -v" \
  --gate "python3 -m unittest tests.test_retry -v" \
  --allow-paths "src/**,tests/**" \
  --deny-paths "**/*.env,**/secrets/**"
```

Or in a Codex prompt: “Use the opencode-delegate skill to implement this, with
a gate of `python3 -m unittest discover -s tests -v`.”

## Notes

- The skill is explicit-invocation only. Codex should not select it silently.
- Codex and OpenCode do not share a session; repeat repository-relative paths.
- Prefer `--worktree` when the Codex thread and the worker might edit the same
  files.
- Read `status` and the artifact before accepting the result.

## Config snippet

`config.example.toml` documents the environment labels used by the worker. It
is an example, not a complete Codex configuration.
