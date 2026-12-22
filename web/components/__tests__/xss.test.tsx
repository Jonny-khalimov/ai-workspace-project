/**
 * Step 11: text from documents and AI answers is UNTRUSTED (a document can contain anything,
 * and the model can be tricked into writing HTML). It must always show as plain text:
 * no tags, no event handlers, no javascript: links. React escapes text by default; these
 * tests make sure our own renderers (answers, tables, chunks) never bypass that.
 */

import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { AnswerMarkdown } from "@/components/chat/answer-markdown";
import { ChunkList } from "@/components/documents/chunk-list";
import { MarkdownTable } from "@/components/documents/markdown-table";
import type { ChunkItem } from "@/lib/documents";
import { I18nProvider } from "@/lib/i18n";
import { allKorean } from "@/lib/i18n/messages/ko";

const ATTACKS = [
  "<script>alert(1)</script>",
  '<img src=x onerror="alert(1)">',
  "[click me](javascript:alert(1))",
  "&lt;script&gt;alert(1)&lt;/script&gt;",
  '<a href="javascript:alert(1)">x</a>',
  "**<svg onload=alert(1)>**",
];

/** No real tag or link an attacker could use may appear in the HTML. (Our own icons are
 * <svg> elements, so we look for what makes markup dangerous, not for the tag names alone.) */
function expectInert(html: string) {
  expect(html).not.toMatch(/<script/i);
  expect(html).not.toMatch(/<img/i);
  expect(html).not.toMatch(/<[a-z][^>]*\son\w+\s*=/i); // any REAL tag with an event handler
  expect(html).not.toMatch(/<a[\s>]/i); // no links at all from untrusted text
  expect(html).not.toMatch(/(href|src)="javascript:/i);
}

const noCitation = () => null;

describe("answers (AnswerMarkdown)", () => {
  it.each(ATTACKS)("shows %s as plain text", (attack) => {
    const html = renderToStaticMarkup(<AnswerMarkdown text={`답변: ${attack} [1]`} renderCitation={noCitation} />);
    expectInert(html);
  });

  it("keeps the attacker's text visible, escaped", () => {
    const html = renderToStaticMarkup(<AnswerMarkdown text="<script>alert(1)</script>" renderCitation={noCitation} />);
    expect(html).toContain("&lt;script&gt;alert(1)&lt;/script&gt;");
  });

  it("does not decode HTML entities into tags", () => {
    // (A JS string on purpose: a JSX attribute string like text="&lt;" is decoded by JSX itself.)
    const html = renderToStaticMarkup(<AnswerMarkdown text={"&lt;b&gt;bold?&lt;/b&gt;"} renderCitation={noCitation} />);
    expect(html).toContain("&amp;lt;b&amp;gt;"); // shown literally as "&lt;b&gt;"
    expect(html).not.toContain("<b>");
  });

  it("renders a markdown link as text, never as a link", () => {
    const html = renderToStaticMarkup(<AnswerMarkdown text="[x](javascript:alert(1)) and [y](https://example.com)" renderCitation={noCitation} />);
    expect(html).toContain("[x](javascript:alert(1))");
    expect(html).not.toMatch(/<a[\s>]/i);
  });

  it("is still safe inside lists, headings and tables", () => {
    const text = ["## <script>x</script>", "- <img src=x onerror=alert(1)>", "", "| a | b |", "|---|---|", "| <script>y</script> | [z](javascript:1) |"].join("\n");
    expectInert(renderToStaticMarkup(<AnswerMarkdown text={text} renderCitation={noCitation} />));
  });
});

describe("tables from documents (MarkdownTable)", () => {
  it.each(ATTACKS)("shows %s in a cell as plain text", (attack) => {
    const html = renderToStaticMarkup(<MarkdownTable markdown={`| 항목 | 내용 |\n|---|---|\n| x | ${attack} |`} />);
    expectInert(html);
  });
});

function chunk(content: string): ChunkItem {
  return {
    id: "c1", chunk_index: 0, chunk_type: "text", content, heading_path: ["<script>h</script>"], page_start: 1,
    page_end: 1, char_count: content.length, token_estimate: 10, block_orders: [0], overlap_chars: 0,
    context: "<img src=x onerror=alert(1)>", search_terms: null, injection_score: 0.99, injection_flagged: true,
    injection_scan: "done",
  };
}

describe("document chunks (ChunkList)", () => {
  it.each(ATTACKS)("shows %s in a chunk as plain text", (attack) => {
    const html = renderToStaticMarkup(
      <I18nProvider messages={allKorean}>
        <ChunkList chunks={[chunk(`본문 ${attack}`)]} />
      </I18nProvider>,
    );
    expectInert(html);
  });
});
