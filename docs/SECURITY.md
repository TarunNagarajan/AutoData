# Security and privacy

Deterministic mode instantiates no network provider. Local mode accepts loopback hosts only and never resolves `OPENROUTER_API_KEY`; live mode accepts only HTTPS `openrouter.ai` and requires that environment key. Authorization headers, raw prompts, provider request/response bodies, solver responses, and hidden chain-of-thought are absent from public artifacts. Intent records contain hashes and status only.

Redaction covers suspicious field names, configured secret environment values, bearer tokens, and common `sk-` forms. It is defense in depth, not a data-loss-prevention system. Candidate dataset artifacts intentionally contain source context and answers. Operators must classify inputs, choose a protected output directory, verify license/privacy authority, and avoid putting secrets in grounding or CLI arguments.

The Docker context excludes environment, output, work, cache, database, and build files. The runtime image installs a wheel and runs as UID 10001. Live smoke tests must use non-sensitive fixtures and explicit spend limits.
