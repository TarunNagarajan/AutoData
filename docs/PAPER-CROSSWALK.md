# Paper-to-code crosswalk

Normative sources: [Meta RAM AutoData](https://facebookresearch.github.io/RAM/blogs/autodata/) and [technical report v3](https://arxiv.org/html/2606.25996v3).

| Behavior | Class | Implementation | Scope note |
|---|---|---|---|
| Data-scientist loop and next-angle feedback | PF adaptation | `pipeline.AutoDataEngine`, `failure_yields` | Deterministic loop; live planner cannot bypass gates. |
| Challenger task creation | PF adaptation | `ChallengerContract`, deterministic/live challengers | Small fixture locally; provider implementation optional. |
| Weak and strong solver attempts | PF | `SolverContract`, deterministic and external checkpoint solvers | Shared envelopes; configurable bounded votes/retries. |
| Pre/post quality verification | PF | `QualityVerifier` at initial and final gates | Heuristic baseline intended for domain extension. |
| Verifiable majority and rubric gap | PF adaptation | named policies, weighted judge, `SeparationVerifier` | Policy-specific thresholds; local replay is EE because strong is an oracle. |
| Bounded criterion judge without hidden reasoning | PF | deterministic/live judges | Criterion scores, confidence, concise rationale only. |
| Failure-driven regeneration | PF adaptation | evidence-linked failure digests and round feedback | New candidate attempts are linked by round/seed; no model CoT retained. |
| Population meta-optimization, T=0.1 | Experimental PF scaffold | `meta.py` | Stable Boltzmann and guarded held-out promotion primitive only; full population lifecycle is not claimed. |
| Persisted state/recovery, leases, budgets | EE | SQLite registry and artifact store | Reliability extension, not paper behavior. |
| Integrity, redaction, provider trust boundary | EE | manifest/integrity, hashing, providers | Security/release extension. |
| Release license/dedup/split/diversity gates | EE | `ReleaseVerifier` | Dataset governance extension. |
