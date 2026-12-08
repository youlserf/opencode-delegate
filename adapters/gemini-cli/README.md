# Gemini CLI adapter

Install the universal skill:

```bash
opencode-delegate install --driver gemini
```

Default target: `~/.gemini/skills/opencode-delegate/`.

## Invocation

Gemini CLI can discover skills automatically. This skill remains explicit:

- frontmatter `disable-model-invocation: true`;
- frontmatter `opencode/autoinvoke: false`;
- no background side effects unless the user asks for a run.

Ask Gemini to “use opencode-delegate” or call the CLI directly:

```bash
opencode-delegate run "Update the changelog from the merged commit list. Gate: python3 scripts/check_changelog.py" \
  --gate "python3 scripts/check_changelog.py" \
  --allow-paths "CHANGELOG.md,docs/**"
```

## Notes

- Pass the gate explicitly; Gemini's own summary is not a gate.
- Use `--no-auto` when a repository contains `./bin/agentctl` but you do not
  want it used as the automatic gate.
- The worker cannot see the Gemini conversation. Include the relevant spec
  paths and constraints in the task.

## Config snippet

`settings.example.json` shows the environment labels and permission hint. Merge
it into your settings.
