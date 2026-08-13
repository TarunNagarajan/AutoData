# Public and résumé-facing claims

Supported after the recorded release suite passes:

- A Python 3.12, deterministic no-network implementation of an AutoData-inspired data-scientist/challenger/weak-strong-solver/verifier/judge loop.
- Transactionally enforced candidate lifecycle and impossible acceptance without eight complete hashed gates.
- Byte-identical deterministic public artifacts across clean runs and fault-injected recovery at every reachable transition in the local fixture.
- Tamper-detecting manifests for summaries, candidate/gate projections, audit, telemetry, and reports.
- Fixed-point concurrent budgets, lease fencing, deduplicated work, corruption recovery, evidence-linked failures, usable dataset export, wheel packaging, and Windows/Linux-oriented tooling.
- Opt-in local and OpenRouter-compatible provider boundaries with separate credential environments and honest ambiguous-remote status.

Not supported by local deterministic evidence:

- Live model throughput, latency, cost, quality, or reliability.
- Reproduction of Meta's reported model-scale gains.
- Exactly-once remote inference.
- Domain-expert legal or computer-science correctness without domain policy validation and human review.
- Privacy or licensing approval for arbitrary operator-provided sources.
- Production-scale semantic deduplication; the current deterministic core uses canonical fingerprints and source-level split claims, with domain extensions expected for embedding/index-based contamination checks.

Every published metric must identify whether it is a local deterministic invariant, a package/CLI observation, or a separately authorized live run. Live observations must include provider/model resolution, run ID, policy, fixture/source scope, attempts, failures, tokens/cost if available, and limitations.
