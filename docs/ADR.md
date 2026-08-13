# Architecture decisions

1. SQLite is the sole lifecycle authority; JSON is a portable projection.
2. Logical run identity includes executable behavior; output location and operational fences do not affect canonical output.
3. Final artifacts are immutable and closed by a manifest plus separate integrity record.
4. Dataset payloads are retained for utility; provider payloads and solver responses are omitted. Output sensitivity follows source sensitivity.
5. PF verifiable-majority and weighted-rubric policies remain distinct from the EE local replay policy.
6. Source-level split claims and canonical fingerprints precede release; domain-scale semantic contamination is an extension point.
7. Lease fences guard mutations and budgets use fixed-point reservations.
8. Local and OpenRouter credentials/endpoints are separate trust boundaries.
9. The deterministic benchmark is hermetic correctness evidence, not a live capability metric.
10. Python 3.12 on Windows and Linux is the supported release target.
11. Meta-optimization remains experimental and cannot bypass normal gates.
