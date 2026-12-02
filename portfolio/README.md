# Copper AI Portfolio Suite

Three runnable projects built on the existing RAG demonstration. Python 3.11+
and its standard library are sufficient for the local suite. No GPU or API key
is needed for the deterministic baseline. Hosted inference is explicitly enabled.

| Project | Entry point | Behavior |
| --- | --- | --- |
| CopperEval | `python -m copper.eval` | Labeled tasks, provenance hashes, reports, regression thresholds and comparisons |
| Copper Service Desk | `python -m copper.desk` | Local tickets, reference guidance, editable drafts and a human review queue |
| MCP Access and Audit Gateway | `python -m copper.gateway` | Project/tool permissions, authenticated MCP/REST, immutable requests, approvals and audit history |

## Start the connected local demo

From the repository root:

```sh
cd portfolio
python3 scripts/demo.py
```

Open **http://127.0.0.1:8791**. Create a fictional ticket titled “Printer offline”
and describe a changed printer IP address. Find guidance, edit the proposed note,
then queue it for review. The ticket has **no recorded note yet**.

The launcher generates three distinct credentials in `copper-data/demo.env`
(file mode 0600). Read the `COPPER_REVIEW_TOKEN` value locally and enter it in
the separate human-review form. Approve or reject the exact requested note.
Approving records it once; rejecting does not record it. The credential is kept
only in page memory. Reload the page to clear it. Do not commit the runtime file.

Stop both processes with Ctrl-C. Restarting preserves tickets, requests, decisions
and idempotency keys in SQLite. The offline answer is a **lexical/extractive
baseline**, not a simulated LLM result. Classification is explicitly labeled
keyword rules. Reference documents and all 40 evaluation cases are fictional.

Run `python3 scripts/verify_local.py` from `portfolio/` for an isolated automated
demonstration. It starts both services, exercises review permissions and approval,
restarts the gateway, verifies duplicate suppression, and evaluates the desk over
HTTP. It needs no provider credentials and cleans up its temporary database.

## Containers with rootless Podman or Docker

```sh
cd portfolio
cp .env.example .env
# Replace every placeholder with a different random value; do not reuse credentials.
podman compose up --build -d
# Docker alternative: docker compose up --build -d
```

Both ports are published on host loopback. The images run as UID 10001 with a
read-only root, dropped capabilities and a shared named volume for SQLite.
The desk container does not receive the reviewer or reader secret. It connects
to the gateway over the Compose network. Back up the volume if preserving data.

`python scripts/container_smoke.py` builds the real images and checks the connected
workflow, including a gateway restart. It uses and removes an isolated Compose
project and volume named `copper-portfolio-check`. It requires a container runtime.

## CopperEval

```sh
cd portfolio
python3 -m copper.eval --candidate extractive --split dev --output copper-data/baseline
python3 -m copper.eval --candidate http --http-url http://127.0.0.1:8791/api/answer \
  --split dev --output copper-data/desk
python3 -m copper.eval compare copper-data/baseline/report.json \
  copper-data/desk/report.json --output copper-data/comparison
```

Each run writes JSON and standalone HTML. Forty explicitly labeled cases are
split into **30 development and 10 holdout** examples. Use `--split holdout`
after settling configuration; do not repeatedly tune on it. `--repeat 3` repeats
each selected request. Reports can be compared only if corpus, dataset, split
and repetition count match. Example regression controls:

```sh
python3 -m copper.eval --candidate extractive --max-error-rate 0 \
  --min-abstention-accuracy 0.8 --output copper-data/regression
```

Exit code 0 means the configured thresholds passed, 1 means a threshold failed,
and 2 means invalid configuration or inputs. Passing these small fixtures is
not evidence of production accuracy.

### Metrics and their limits

- Retrieval recall compares retrieved IDs with expected document IDs.
- Citation ID precision checks expected sources; it does not prove every claim
  in an answer is supported. The original RAG app returns retrieved-context
  citations, which the adapter explicitly labels as such.
- Answer-term recall is a simple substring proxy, not semantic correctness.
- Abstention accuracy checks the labeled unknown-answer cases.
- Schema errors and HTTP failures count as failures rather than disappearing
  from denominators. Median and p95 include all request attempts.
- Token counts are provider-reported. Missing usage is `null`, not zero.
  `--input-price` and `--output-price` accept USD per million tokens and estimate
  cost for **observed usage only**. Failed/unreported calls may still cost money.
- Unsupported-answer rate is `null` until a human supplies exact-response
  verdicts. A manual JSON file maps `case-id:repetition` to
  `{"grounded": false, "response_sha256": "..."}`. Hash the normalized response
  using `copper.common.digest`. A verdict with a mismatched response hash is ignored.

The report records corpus and dataset hashes, candidate mode, model ID and raw
per-case results. Do not publish latency from a small local run as a cloud benchmark.

### Hosted model adapter

Configure these in your shell or container environment. The local launcher does
not automatically load arbitrary `.env` files; its generated file holds demo
credentials only.

```sh
export COPPER_PROVIDER=openai
export COPPER_MODEL_URL=https://api.openai.com/v1/chat/completions
export COPPER_MODEL=your-provider-model-id
export COPPER_MODEL_KEY=your-provider-key
python3 scripts/demo.py
# Direct evaluation:
python3 -m copper.eval --candidate openai --output copper-data/hosted
```

The adapter sends an OpenAI-compatible chat-completion request with JSON-object
output. The selected provider/model must support that interface. Requests have
a deadline and bounded output; there are **no automatic paid inference retries**.
Bad JSON, missing credentials, unavailable upstreams and out-of-context citation
IDs are visible failures. Citation validation still cannot prove semantic grounding.
No provider credential is sent to the browser or gateway. No live paid-model run
is required by the tests or CI.

### Connect the original TypeScript/pgvector demo

The original application remains at the repository root. To evaluate the same
support corpus through it:

```sh
python3 portfolio/scripts/export_corpus.py copper-support-docs
# Start its database and supply OPENAI_API_KEY as documented in the root README.
npm run build
npm run ingest -- copper-support-docs
npm start
# In another terminal:
cd portfolio
python3 -m copper.eval --candidate http --http-format rag-chat \
  --http-url http://127.0.0.1:8787/chat --output copper-data/pgvector
```

The original ingester appends rows. Use a fresh demo database or deliberately
clear/rebuild the demo chunks before reingestion; this suite does not silently
delete an existing corpus. Embedding and chat calls use the configured provider
and can incur charges. The adapter maps exported `source-id.md` to `source-id`.
Abstention is inferred from the original app's response text in this explicit
adapter mode; review the raw results. HTTP candidates using the Copper schema
must return an explicit boolean instead.

## Gateway API and MCP

The gateway is stateless Streamable HTTP MCP at `/mcp`, protocol **2025-06-18**.
Send both `Accept: application/json, text/event-stream` and
`MCP-Protocol-Version: 2025-06-18`. It supports `initialize`, `ping`, `tools/list`,
`tools/call` and initialized/cancelled notifications. Notifications return 202;
GET `/mcp` returns 405 because SSE is not offered. Every request needs the client
bearer token. Host and Origin checks apply even to the health route.

| Tool | Permission and behavior |
| --- | --- |
| `tickets_get` | Reads only a ticket in a permitted project |
| `notes_search` | Searches the shared public reference corpus; not private tenant data |
| `tickets_add_note` | Queues an immutable note; does not approve or execute it |

The REST equivalent is `POST /tools/call` with `name` and `arguments`.
`tickets_add_note` requires `project`, `ticket_id`, `content` and
`idempotency_key`. Reusing a key with different arguments returns 409. Same-key
retries return the same action, including after a restart. Service Desk gateway
requests use at most two bounded retries for transport failures and HTTP
429/502/503/504; permanent errors and invalid responses are not retried. Hosted
inference remains single-attempt by default.

Reviewer-only REST routes are `GET /review/pending`, `GET /review/audit` and
`POST /review/decide` with `{"id":"action-id","approve":true}`. Agent tokens
cannot access these routes. Approval rechecks current loaded permissions and
expiry, then commits the note, final state and audit event in one SQLite
transaction. Concurrent approval/retry requests record one note. No shell or
arbitrary filesystem tool is exposed. Denials, collisions and decisions are audited
without logging tokens or full note bodies.

For different scopes, set `COPPER_POLICY_FILE` to a private JSON file mapping
client names to `token`, `projects` and `tools`. Restart to load changes. Reviewer
credentials remain separate in `COPPER_REVIEW_TOKEN`. Example policies and protocol
requests are covered by the test suite.

### Trust and operating limits

This is a local developer portfolio application, not a multi-tenant hosted service.
The Service Desk has no end-user login and assumes a trusted local operator.
Direct shell/database access is outside the tool gateway's authorization boundary.
The reviewer is trusted across configured projects. Shared reference documents
are public; only tickets/actions are project-scoped. Policies and credentials
are loaded at startup. Originless authenticated agent requests are supported;
browser requests with unapproved origins are refused.

The gateway is **not an OS sandbox**. Public hosting requires identity-aware TLS,
per-user review authorization, resource/rate limits and an operating threat model.
SQLite and the eight-tool-call concurrency cap suit a small local demonstration.
Structured responses and human review reduce failure impact; they do not make
model output trustworthy by themselves.

## Verification and contribution

```sh
cd portfolio
python3 -m unittest discover -s tests -v
python3 -m compileall -q copper
node --check copper/web/app.js
```

The suite exercises the connected HTTP workflow, MCP messages, permission denials,
cross-project ticket access, malformed inputs, rejection/expiry/revocation,
concurrent approvals, duplicate suppression after SQLite reopen, evaluation
failure denominators, exact-response verdicts, hosted-adapter failures and report
escaping. Hosted-adapter tests use controlled responses, not live paid services.

The GitHub workflow runs Python 3.11–3.13 tests, a development baseline report,
the actual Compose smoke test, and the existing TypeScript build/tests. Check the
workflow result at your exact commit rather than assuming a test file proves a pass.

Source is provided under the repository's MIT license. Files under `copper/data/` are
fictional examples authored for this portfolio and are not client records.
