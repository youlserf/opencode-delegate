---
description: Cancel a running opencode-delegate job cleanly (process group + cancel flag).
argument-hint: "[job-id]"
allowed-tools: Bash(opencode-delegate cancel*), Bash(oc-exec cancel*)
disable-model-invocation: true
---

Run `opencode-delegate cancel $ARGUMENTS` and report the preserved terminal `status` (`cancelled` or already finished state).
