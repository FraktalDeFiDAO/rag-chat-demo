# Implementation and validation log

Scope: CopperEval, Copper Service Desk and an MCP access/audit gateway, integrated
in the existing RAG repository while retaining the original TypeScript demo.

Acceptance criteria:

- The local workflow works with no paid service or external account.
- Hosted inference is explicit and failures remain visible.
- Evaluation cases, corpus and model settings are inspectable.
- Agents cannot approve actions or cross ticket project scopes.
- Rejected, expired and revoked actions do not write notes.
- Approved actions survive restart and concurrent retries do not duplicate notes.
- Reports distinguish proxy metrics, manual judgments and missing usage.
- Podman/Docker source configuration and CI smoke checks are included.

Implementation decisions: standard-library Python services avoid a new dependency
chain. The frontend is a self-contained, accessible HTML/CSS/JavaScript application
so the suite can run without a build step. Existing Rust/Vue projects remain
available; this suite exposes HTTP APIs that those interfaces can integrate with.
The original RAG application has an explicit evaluation adapter and corpus exporter.

Local validation results and remote workflow results are reported in the pull
request. No live paid-provider calls are made during this implementation.

Local verification: 24 Python tests; cross-process HTTP ticket/review/restart
smoke check; 30 development evaluation cases through the running HTTP desk with
zero errors; packaged wheel installation and evaluation outside the source tree;
JavaScript syntax check; original TypeScript build and its 3 tests. The 30-case
result describes these handcrafted fixtures, not production model accuracy.

Container configuration and a real image-build smoke check are provided in CI.
Docker/Podman are unavailable in the local execution environment. Visual browser
QA could not be completed because the browser could not reach the local service.
Hosted-provider behavior is tested with controlled HTTP responses, without paid
API calls. These limits are retained in the pull request validation notes.
