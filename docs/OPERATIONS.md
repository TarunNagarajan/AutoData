# Operations

Use Python 3.12. `init` creates an environment template and run-plan example; `doctor` checks runtime and SQLite WAL; `preflight` validates one configured run; `selftest` exercises solver and QV contracts. A failed preflight/self-test blocks `run`.

Run and resume must use the same recipe or explicit run ID. `resume` invokes the same authoritative recovery path as `run`; it validates complete final runs, rehydrates completed rounds, and recomputes incomplete/corrupt rounds. `status`, `inspect`, and `report` show summary plus integrity. `failures summarize` reports failure/evidence counts. `export` refuses runs with broken integrity or failed dataset release gates. `cancel` writes a durable marker checked before each new round.

For deterministic validation:

```text
python -m unittest discover -s tests -v
autodata-engine benchmark --fresh --output-dir work/benchmark
autodata-engine manifest verify work/benchmark/runs/<run-id>
autodata-engine validate work/benchmark/runs/<run-id>
```

Run directories are immutable after manifest finalization. Adding or modifying a release artifact makes verification fail. Corrupt JSON checkpoints are retained as `.corrupt-<hash>` and regenerated. Never manually edit an accepted run and continue to call it verified.

Live mode is opt-in. Set `OPENROUTER_API_KEY` only in the process environment and use the fixed OpenRouter HTTPS endpoint. Local mode is loopback-only and uses `AUTODATA_LOCAL_API_KEY` if needed. Infrastructure failures are distinct from quality failures and do not enter `REFINE`.

Operational limitations: lease renewal occurs at round boundaries, so configure candidate count and provider timeout so a round remains below the lease TTL. Remote provider requests are at-least-once and can remain ambiguous. Cancellation is cooperative between rounds, not an immediate process kill.
