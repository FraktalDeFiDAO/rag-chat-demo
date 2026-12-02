# rag-chat-demo

## Copper portfolio projects

The repository now also contains three connected, independently runnable projects
in [`portfolio/`](portfolio/README.md): **CopperEval**, **Copper Service Desk**,
and an **MCP Access and Audit Gateway**. Start the local suite without an API key
with `cd portfolio && python3 scripts/demo.py`. It includes a labeled evaluation
corpus, report comparison, a support review interface, project/tool permissions,
durable approvals and duplicate suppression. The original demo below is retained.


A minimal, honest RAG (retrieval-augmented generation) chat demo: ingest markdown files, embed them into Postgres with pgvector, and chat against them with citations. TypeScript, Express, OpenAI API, pgvector. One table, one index, no framework magic.

Built by Copper Tone Technologies (Baton Rouge, LA) as a portfolio piece. It is a demo, not a claim about client deployments.

## Run it

Requirements: Node 20+, Docker or Podman with compose, an OpenAI API key.

```bash
docker compose up -d db          # or: podman compose up -d db
npm install
npm run build
OPENAI_API_KEY=... npm run ingest   # loads seed-docs/
OPENAI_API_KEY=... npm start        # serves http://localhost:8787
```

Open http://localhost:8787 and ask "what are the rates" or "how does retrieval work". Answers cite the seed documents. Questions the docs cannot answer get a plain "context does not contain the answer" reply.

## How it works

- `src/chunk.ts` splits markdown on headings, caps chunks at 1200 chars.
- `src/ingest.ts` embeds each chunk (`text-embedding-3-small`) and stores it with the source filename and heading.
- `src/server.ts` embeds the question, pulls the 5 nearest chunks by cosine distance, and asks the chat model to answer only from those chunks with `[n]` citations.
- `public/index.html` is a small page that shows answers with their citations. All dynamic text is written with `textContent`, no HTML injection.

## Tests

```bash
npm test    # unit tests for the chunker, no API key needed
```

## Limits

Five-chunk context, no reranking, no auth, no rate limiting. Those are production concerns this demo deliberately leaves out; the README says so rather than pretending otherwise.
