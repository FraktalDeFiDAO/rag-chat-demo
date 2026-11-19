// Split markdown into sections by headings, then cap each chunk by characters.
export interface Chunk {
  heading: string | null;
  content: string;
}

export function chunkMarkdown(text: string, maxChars = 1200): Chunk[] {
  const sections: Chunk[] = [];
  let heading: string | null = null;
  let buffer: string[] = [];

  const flush = () => {
    const body = buffer.join("\n").trim();
    if (!body) return;
    for (let i = 0; i < body.length; i += maxChars) {
      sections.push({ heading, content: body.slice(i, i + maxChars) });
    }
    buffer = [];
  };

  for (const line of text.split("\n")) {
    const m = /^(#{1,3})\s+(.*)$/.exec(line);
    if (m) {
      flush();
      heading = m[2].trim();
    } else {
      buffer.push(line);
    }
  }
  flush();
  return sections;
}
