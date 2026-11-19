import OpenAI from "openai";

// Lazy client so the server and tests can start without a key; only
// /chat and ingest actually need OPENAI_API_KEY.
let client: OpenAI | null = null;
function openai(): OpenAI {
  if (!client) client = new OpenAI({ apiKey: process.env.OPENAI_API_KEY ?? "unset" });
  return client;
}

export async function embed(texts: string[]): Promise<number[][]> {
  const res = await openai().embeddings.create({
    model: process.env.EMBED_MODEL ?? "text-embedding-3-small",
    input: texts,
  });
  return res.data.map((d) => d.embedding);
}

export async function answer(
  question: string,
  context: { source: string; heading: string | null; content: string }[],
): Promise<string> {
  const ctx = context
    .map(
      (c, i) =>
        `[${i + 1}] source=${c.source}${c.heading ? ` heading=${c.heading}` : ""}\n${c.content}`,
    )
    .join("\n\n---\n\n");
  const res = await openai().chat.completions.create({
    model: process.env.CHAT_MODEL ?? "gpt-4o-mini",
    messages: [
      {
        role: "system",
        content:
          "Answer only from the provided context. Cite sources as [1], [2] after each sentence that uses them. If the context does not contain the answer, say so plainly.",
      },
      { role: "user", content: `Context:\n${ctx}\n\nQuestion: ${question}` },
    ],
  });
  return res.choices[0].message.content ?? "";
}
