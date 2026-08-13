# Provenance

Run identity binds canonical configuration, source content hash and revision, policy, fixture parameters, and a hash of the installed package's Python implementation. Output location is excluded. Every candidate binds source/context hash, prompt hash (never prompt text), reasoning angle, evidence spans/excerpt hash, intended use, and lineage. Solver records bind profile metadata and response hash without response text.

The final manifest records engine/software identity, policy classification, source hashes, provider/model resolution, deterministic parameters, omissions, and the hash inventory. `integrity.json` binds the manifest bytes and inventory root. Verification recomputes every file hash, rejects unlisted files, reconciles summary counts, and proves accepted rows contain all required gate hashes.
