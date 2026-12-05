import { describe, expect, it } from "vitest";
import { JOURNAL, loadArticles, parseArticle } from "./articles";
import { renderJournalMarkdown } from "./markdown";

const FRONT = `---
id: note-x
title: T
subtitle: S
date: 2026-09-01
readTime: 3 min read
category: Lab Note
tags: ["#a", "#b"]
excerpt: E
authors:
  - name: N
    role: R
---
`;

describe("parseArticle", () => {
  it("reads front-matter and keeps the body", () => {
    const a = parseArticle("x/note-x.md", `${FRONT}\n## Body\n`);
    expect(a).toMatchObject({ id: "note-x", date: "2026-09-01", category: "Lab Note", tags: ["#a", "#b"] });
    expect(a.authors).toEqual([{ name: "N", role: "R" }]);
    expect(a.body.trim()).toBe("## Body");
  });

  it.each([
    ["no front-matter", "## Body", /missing --- front-matter/],
    ["id mismatch", FRONT.replace("id: note-x", "id: other"), /"id" must match the file name "note-x"/],
    ["bad category", FRONT.replace("Lab Note", "Blog"), /"category" must be one of/],
    ["bad date", FRONT.replace("2026-09-01", "Sept 1"), /"date" must be YYYY-MM-DD/],
    ["unquoted # tag", FRONT.replace('["#a", "#b"]', "\n  - #a"), /"tags" must be a list of strings/],
    ["missing title", FRONT.replace("title: T\n", ""), /"title" must be a non-empty string/],
    ["bad yaml", FRONT.replace("title: T", "title: [unclosed"), /invalid front-matter YAML/],
  ])("rejects %s", (_label, raw, message) => {
    expect(() => parseArticle("x/note-x.md", raw)).toThrow(message);
  });
});

describe("loadArticles", () => {
  it("collects per-file errors and sorts newest first", () => {
    const older = FRONT.replace(/note-x/g, "a-old").replace("2026-09-01", "2026-01-01");
    const { articles, errors } = loadArticles({
      "c/a-old.md": older,
      "c/note-x.md": FRONT,
      "c/broken.md": "no front-matter",
    });
    expect(articles.map((a) => a.id)).toEqual(["note-x", "a-old"]);
    expect(errors).toEqual([expect.stringContaining("c/broken.md")]);
  });
});

describe("content/journal", () => {
  it("loads every article without errors", () => {
    expect(JOURNAL.errors).toEqual([]);
    expect(JOURNAL.articles.map((a) => a.id).sort()).toEqual([
      "lab-note-01-metric-inversion",
      "lab-note-02-evidence-backed-dual-veto",
    ]);
  });

  it("renders every article without directive errors", () => {
    for (const article of JOURNAL.articles) {
      const { html } = renderJournalMarkdown(article.body);
      expect(html, article.id).not.toContain("journal-widget-error");
    }
  });

  it("ports Lab Note 01 with its three widgets, math and table", () => {
    const note = JOURNAL.articles.find((a) => a.id === "lab-note-01-metric-inversion")!;
    const { html, slots } = renderJournalMarkdown(note.body);
    expect(slots.filter((s) => s.kind === "widget").map((s) => s.name)).toEqual([
      "DiffLoupe",
      "HoldTimelineSlider",
      "LayerStack3D",
    ]);
    expect(html).toContain('class="math-display-block"');
    expect(html).toContain("katex");
    expect(html).toContain('<table class="optic-table">');
    expect(html).toContain("Lab Note Scope &amp; Public Policy (§O1):");
    expect(html).toContain("threshold of ≥ 3.20.");
  });
});
