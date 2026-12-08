---
description: Run opencode-delegate environment diagnostics (Python, git, opencode, models, state, skill).
argument-hint: "[--model MODEL] [--driver DRIVER]"
allowed-tools: Bash(opencode-delegate doctor*), Bash(oc-exec doctor*)
disable-model-invocation: true
---

Run `opencode-delegate doctor $ARGUMENTS` and report overall `status` plus any `warn` or `fail` checks.
