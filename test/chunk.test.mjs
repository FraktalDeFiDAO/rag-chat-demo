import { test } from "node:test";
import assert from "node:assert/strict";
import { chunkMarkdown } from "../dist/chunk.js";

test("splits on headings and keeps heading on each chunk", () => {
  const md = "# Alpha\n\nfirst body\n\n## Beta\n\nsecond body";
  const chunks = chunkMarkdown(md);
  assert.equal(chunks.length, 2);
  assert.equal(chunks[0].heading, "Alpha");
  assert.equal(chunks[0].content, "first body");
  assert.equal(chunks[1].heading, "Beta");
  assert.equal(chunks[1].content, "second body");
});

test("splits long bodies into multiple chunks under maxChars", () => {
  const body = "x".repeat(3000);
  const chunks = chunkMarkdown(`# T\n\n${body}`, 1200);
  assert.equal(chunks.length, 3);
  for (const c of chunks) {
    assert.ok(c.content.length <= 1200);
    assert.equal(c.heading, "T");
  }
});

test("skips empty sections", () => {
  const chunks = chunkMarkdown("# A\n\n# B\n\nreal content");
  assert.equal(chunks.length, 1);
  assert.equal(chunks[0].heading, "B");
});
