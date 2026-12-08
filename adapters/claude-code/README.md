# Claude Code adapter

Install the universal skill, or the full plugin bundle (skill + `/opencode-delegate:*` slash commands):

```bash
opencode-delegate install --driver claude           # skill -> ~/.claude/skills/opencode-delegate/
opencode-delegate install --driver claude --plugin  # plugin -> ~/.claude/plugins/opencode-delegate/
```

From GitHub in Claude Code: `/plugin marketplace add <owner>/opencode-delegate`
then `/plugin install opencode-delegate@opencode-delegate`. Slash commands:
`/opencode-delegate:run`, `status`, `result`, `cancel`, `doctor`.

## Invocation

The skill is manual-only (`disable-model-invocation: true`). Ask Claude Code to
use `opencode-delegate` explicitly, or run the CLI yourself:

```bash
opencode-delegate run "Add the --json flag described in docs/spec.md. Gate: python3 -m unittest tests.test_cli -v" \
  --gate "python3 -m unittest tests.test_cli -v" \
  --allow-paths "src/**,tests/**"
```

## Notes

- Keep the task self-contained; the OpenCode worker cannot read the Claude
  Code conversation.
- Use `--gate`, not Claude Code's own confidence, as the completion signal.
- Use `--background` for long work and poll with `status`.
- The worker is a separate process with its own permission model. Never put
  credentials in a task string.

## Config snippet

`settings.example.json` is illustrative. Merge the keys you need into your
Claude Code settings; do not replace an existing file wholesale.
