# Architecture

## Control plane

The orchestrator is deterministic code. Challenger, solver, and judge implementations return data through contracts but cannot mutate lifecycle state. `SQLiteRegistry.advance_candidate` is the sole transition write path: it validates the in-memory transition table, persisted current state, active lease fence, gate payload shape, artifact hash, and all acceptance prerequisites in one transaction. A database projection records immutable transitions and gate payloads; public projections exclude operational fence numbers so clean and recovered runs remain byte-identical.

PF stages are challenge generation, initial quality verification, weak evaluation, strong evaluation, bounded judging, final quality verification, evidence checking, failure-directed next-angle feedback, and acceptance/separation policy. EE stages are run planning, software-aware identity, locking, budgets, provider intents, recovery, artifact integrity, registry, export, telemetry, and release governance.

## Data plane

Candidates carry stable IDs, schema version, source references, context/question/reference answer, aliases, positive integer rubric weights capped at seven, reasoning tags, angle, claims-to-evidence, intended use, prompt hash, and lineage. The persisted dataset projection includes the task and evidence data. Solver envelopes retain provider/model/profile metadata and response hashes but omit response text. Judges retain bounded criterion scores, normalized totals, confidence, and concise rationale; hidden chain-of-thought is neither requested nor retained.

Quality verification checks schema, answer, aliases, rubric completeness, malformed weights, task mix, abstention, manipulation, generic answerability, answer copying, numerology, source/evidence hashes and spans, grounding, contradiction signals, context leakage, duplicates, and train/eval contamination. Release checks add license presence, final QV, dedup, contamination, evidence, judge agreement, diversity, concentration, and unique IDs.

## Recovery and integrity

Each round has a canonical checkpoint hash and candidate projection hash. A completed round can reconstruct fingerprints, source splits, candidate states, gates, transitions, budget consumption, and attempt telemetry. An incomplete deterministic round is rolled back to its prior durable boundary, including consumed/reserved budget, and safely rerun. Every final artifact except `manifest.json` and `integrity.json` is hashed into a canonical inventory; integrity binds the manifest hash and inventory root. Validation also reconciles summary counts and accepted gate closure.

Provider calls are at-least-once. Intent hashes are persisted before calls; timeout/transport uncertainty is `ambiguous`, never exactly-once. Deterministic mode creates no provider and therefore has a hard no-network boundary.
