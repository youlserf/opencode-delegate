# Driver installation and invocation

`opencode-delegate` is the runtime. The skill is a thin, driver-agnostic
instruction file. Install it once per driver and invoke the same CLI everywhere.

## Universal install

```bash
opencode-delegate install --driver claude [--plugin]
opencode-delegate install --driver codex
opencode-delegate install --driver gemini
opencode-delegate install --driver antigravity [--plugin]
```

Add `--plugin` (`claude`, `antigravity`) to install the full plugin bundle
(`.claude-plugin/plugin.json` + `/opencode-delegate:*` commands, or
Antigravity `plugin.json` + bundled skill). Add `--dry-run` to preview paths
and `--target-dir <path>` to override defaults.

The installer symlinks `SKILL.md` and `references/` when supported, falling back
to copying. Adapter notes, manifests, and config snippets are copied.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `OPENCODE_DELEGATE_BIN` | `opencode` | Worker executable. May contain argv, e.g. `uvx opencode`. |
| `OPENCODE_DELEGATE_MODEL` | `opencode/default` | Default model id. |
| `OPENCODE_DELEGATE_DRIVER` | `opencode` | Metering label only. |
| `OPENCODE_DELEGATE_STATE` | XDG state dir | Job and ledger root. |
| `OC_EXEC_STATE` | unset | Legacy state override. |
| `OPENCODE_DELEGATE_DEPTH` | `0` | Recursion ceiling. The executor sets this to `depth + 1` for the worker. |

State resolution order:

1. `OPENCODE_DELEGATE_STATE`
2. `OC_EXEC_STATE`
3. `$XDG_STATE_HOME/opencode-delegate`
4. `~/.local/state/opencode-delegate`

## Claude Code

Default target: `~/.claude/skills/opencode-delegate/`.

```bash
opencode-delegate install --driver claude
```

Invoke explicitly by asking for the skill or by running the CLI from a shell.
The skill sets `disable-model-invocation: true`, so Claude Code does not select
it automatically. Keep the gate command in the task or in `--gate`; do not rely
on Claude Code's own test runner to prove the worker's result.

See `adapters/claude-code/settings.example.json`.

## Codex CLI

Default target: `~/.codex/skills/opencode-delegate/`.

```bash
opencode-delegate install --driver codex
```

Codex reads repository `AGENTS.md` files natively. The skill is still explicit:
mention `opencode-delegate` by name, or call the CLI directly. Keep the task
self-contained because the Codex thread is not visible to the OpenCode worker.

See `adapters/codex/config.example.toml`.

## Gemini CLI

Default target: `~/.gemini/skills/opencode-delegate/`.

```bash
opencode-delegate install --driver gemini
```

Gemini CLI may auto-load skills. The frontmatter key `opencode/autoinvoke:
false` and `disable-model-invocation: true` document that this skill is
manual-only. Mention it explicitly in the prompt.

See `adapters/gemini-cli/settings.example.json`.

## Antigravity

Default targets: `~/.gemini/config/skills/opencode-delegate/` (skill) or
`~/.gemini/config/plugins/opencode-delegate/` (`--plugin`).

```bash
opencode-delegate install --driver antigravity --plugin
```

Antigravity discovers the bundled `plugin.json` and `skills/opencode-delegate/`
directory automatically, or loads the standalone skill when installed without
`--plugin`. Pass `--target-dir` to override the root.

See `adapters/antigravity/config.example.json`.

## Verify any install

```bash
opencode-delegate doctor --driver claude
opencode-delegate install --driver claude --dry-run
```

`doctor` reports Python, git, the worker binary, the state directory, the model,
the detected driver, and whether `SKILL.md` is discoverable.
