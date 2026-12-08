# opencode-delegate

Bounded, gated, metered delegation to the OpenCode CLI from any coding agent.

## Run / test

```bash
python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 benchmarks/token_savings.py
```

## Boundaries

- Canonical work state lives in `work/items/` or `HANDOFF.md`.
- Runtime jobs and the metering ledger live outside the repository, under the
  state directory documented in `README.md`.
