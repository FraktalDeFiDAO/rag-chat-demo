# How this demo works

## Ingestion

Markdown files are split into chunks by heading. Each chunk is embedded with the OpenAI embeddings API and stored in Postgres with the pgvector extension.

## Retrieval

A question is embedded with the same model. The five nearest chunks by cosine distance are pulled from pgvector and passed to the chat model as context.

## Answering

The chat model is instructed to answer only from the provided context and to cite the chunk numbers it used. If the context does not contain the answer, it says so.

## Limits

Five chunks is a small context window. Larger deployments add reranking, hybrid search and per-document filters. This demo keeps one table and one index on purpose.
