import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { chunkMarkdown } from "./chunk.js";
import { insertChunk, pool } from "./db.js";
import { embed } from "./llm.js";

const dir = process.argv[2] ?? "seed-docs";

const files = (await readdir(dir)).filter((f) => f.endsWith(".md"));
let count = 0;
for (const file of files) {
  const text = await readFile(path.join(dir, file), "utf8");
  const chunks = chunkMarkdown(text);
  const vectors = await embed(chunks.map((c) => c.content));
  for (let i = 0; i < chunks.length; i++) {
    await insertChunk(file, chunks[i].heading, chunks[i].content, vectors[i]);
    count++;
  }
  console.log(`${file}: ${chunks.length} chunks`);
}
console.log(`ingested ${count} chunks from ${files.length} files`);
await pool.end();
