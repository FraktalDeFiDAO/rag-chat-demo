import express from "express";
import { pool, searchChunks } from "./db.js";
import { answer, embed } from "./llm.js";

const app = express();
app.use(express.json());
app.use(express.static("public"));

app.post("/chat", async (req, res) => {
  const question = String(req.body?.question ?? "").trim();
  if (!question) {
    res.status(400).json({ error: "question is required" });
    return;
  }
  try {
    const [qVec] = await embed([question]);
    const chunks = await searchChunks(qVec, 5);
    if (chunks.length === 0) {
      res.json({ answer: "No documents ingested yet.", citations: [] });
      return;
    }
    const text = await answer(question, chunks);
    res.json({
      answer: text,
      citations: chunks.map((c, i) => ({
        n: i + 1,
        source: c.source,
        heading: c.heading,
      })),
    });
  } catch (err) {
    res.status(500).json({ error: String(err) });
  }
});

app.get("/health", async (_req, res) => {
  const { rows } = await pool.query<{ n: string }>("SELECT count(*) AS n FROM chunks");
  res.json({ ok: true, chunks: Number(rows[0].n) });
});

const port = Number(process.env.PORT ?? 8787);
app.listen(port, () => console.log(`rag-chat-demo listening on :${port}`));
