# Recovery

The durable boundary is a completed round checkpoint whose self-hash and candidate hash both verify. On resume, each completed round restores dedup fingerprints, source split claims, candidate states, gate records, transition history, fixed-point budget consumption, and attempt telemetry. Invalid or incomplete rounds are reset transactionally; reserved and consumed budget from that incomplete deterministic round is reversed before rerun.

Malformed checkpoint JSON is retained under a content-hash backup. Valid-but-tampered final artifacts are not recovered silently: manifest verification fails and the operator must rerun into a clean directory or restore trusted artifacts. Finalized runs are returned only when manifest verification succeeds.

Remote calls remain at-least-once. Pending intent is written before transport. A timeout or URL error becomes an ambiguous intent; operators must reconcile it rather than assuming the provider did or did not commit.
