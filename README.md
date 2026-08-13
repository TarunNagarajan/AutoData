# AutoData Meta Agent

AutoData Meta Agent is a Python 3.12 engine for agentic synthetic-data creation and evaluation inspired by Meta AI's AutoData/Agentic Self-Instruct work. It provides a deterministic, no-network reference path and opt-in local or OpenRouter-compatible provider paths. The deterministic orchestrator—not a model—enforces the candidate lifecycle, quality gates, weak/strong evaluation, bounded judging, release checks, and recovery rules.

The normative sources are the [Meta RAM write-up](https://facebookresearch.github.io/RAM/blogs/autodata/) and [technical report v3](https://arxiv.org/html/2606.25996v3). **PF** labels paper-faithful behavioral adaptations. **EE** labels reliability, security, portability, and scale additions. This project reproduces the workflow shape; it does not claim Meta's model-scale results.

## What is implemented

Each candidate follows the persisted lifecycle:

`READY -> CHALLENGE -> VERIFY -> WEAK_EVAL -> STRONG_EVAL -> JUDGE -> ACCEPTED | REFINE -> CHALLENGE | EXHAUSTED | REJECTED`

Acceptance is a SQLite invariant requiring hashed `challenge`, `quality_initial`, `weak_eval`, `strong_eval`, `judge`, `quality_final`, `evidence`, and `release` gates. Direct transition writes are disabled. Completed rounds retain full usable task records and redacted solver envelopes; solver responses, raw prompts, provider payloads, credentials, and hidden chain-of-thought are not persisted. Manifests close over every release artifact and validators recompute hashes and summary/gate consistency.

EE reliability includes deterministic software-aware run IDs, content hashes, round checkpoints, same-run state rehydration, corruption backup, SQLite WAL, renewable fenced leases, fixed-point budget reservations, locked deduplicated queues, bounded concurrency/retries, explicit provider intents and ambiguous outcomes, compact telemetry, registry, export, and release verification.

## Install and run

```text
python -m pip install -e .
autodata-engine init
autodata-engine doctor
autodata-engine selftest
autodata-engine run --mode deterministic --rounds 3 --candidates 6
autodata-engine status outputs/runs/<run-id>
autodata-engine failures summarize outputs/runs/<run-id>
autodata-engine manifest verify outputs/runs/<run-id>
autodata-engine export outputs/runs/<run-id> outputs/data.jsonl
```

Windows and POSIX setup/run/validation scripts are under `scripts/`. A wheel install exposes the same `autodata-engine` entry point. The Docker image installs a wheel and runs as a non-root user.

## Provider modes

- `deterministic`: strictly local contracts; no provider object and no network request.
- `local`: loopback-only OpenAI-compatible endpoint. It may use `AUTODATA_LOCAL_API_KEY`; it never reads `OPENROUTER_API_KEY`.
- `live`: HTTPS `openrouter.ai` endpoint only and explicit `OPENROUTER_API_KEY` from the process environment.

Local/live mode requires challenger, weak, judge, and target checkpoint model identifiers. Provider intents store hashes and status, not request bodies. Network uncertainty is recorded as ambiguous rather than claimed exactly once.

## Benchmark and claims

`autodata-engine benchmark --fresh --output-dir <empty-dir>` runs a hermetic deterministic fixture and writes `benchmark.json`, `benchmark.integrity.json`, and a verified run manifest. It is a correctness/recovery smoke benchmark, not evidence of live-model throughput or quality. See `docs/CLAIMS.md` and the generated `HANDOFF.md` for measured results and limitations.

The checked-in release benchmark generated 32 deterministic candidates and accepted 6 after all eight required gates. The release-invariant suite also verifies byte-identical recovery after crashes at every one of eight reachable transition points. The current suite contains 21 tests; rerun it with `python -m unittest discover -s tests -v`. These are local correctness and recovery measurements, not claims about live-model quality or throughput.

## Security and data handling

Credentials must be environment references only. Do not place secrets in grounding or CLI arguments. Accepted dataset artifacts intentionally contain context, questions, answers, rubrics, and evidence mappings, so the output directory must be treated according to source sensitivity. Use only sources whose license and privacy status permit the configured export. Public summaries and audit records omit provider payloads and prompt bodies; content-aware redaction removes configured secret environment values and common bearer/key patterns.

Further details: `docs/ARCHITECTURE.md`, `docs/OPERATIONS.md`, `docs/SECURITY.md`, `docs/RECOVERY.md`, `docs/PROVENANCE.md`, and `docs/PAPER-CROSSWALK.md`.
