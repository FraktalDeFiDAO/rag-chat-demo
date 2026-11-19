import pg from "pg";

const { Pool } = pg;

export const pool = new Pool({
  connectionString:
    process.env.DATABASE_URL ??
    "postgres://rag:ragdemo@localhost:5433/ragdemo",
});

export interface ChunkRow {
  id: number;
  source: string;
  heading: string | null;
  content: string;
}

export async function insertChunk(
  source: string,
  heading: string | null,
  content: string,
  embedding: number[],
): Promise<void> {
  await pool.query(
    "INSERT INTO chunks (source, heading, content, embedding) VALUES ($1, $2, $3, $4::vector)",
    [source, heading, content, `[${embedding.join(",")}]`],
  );
}

export async function searchChunks(
  embedding: number[],
  limit = 5,
): Promise<ChunkRow[]> {
  const { rows } = await pool.query<ChunkRow>(
    "SELECT id, source, heading, content FROM chunks ORDER BY embedding <=> $1::vector LIMIT $2",
    [`[${embedding.join(",")}]`, limit],
  );
  return rows;
}
