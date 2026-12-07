import { Fragment, type ReactNode } from "react";

import { MarkdownTable } from "@/components/documents/markdown-table";

/**
 * A deliberately small Markdown renderer for answers: paragraphs, headings, bullet and
 * numbered lists, tables, **bold** and `code`. Citation markers like [1] become chips.
 * (No library: the model is told to write short lists and tables, and owning the renderer
 * makes it easy to put clickable chips inside the text.)
 */

type Props = {
  text: string;
  /** Called with the shown number when a chip is clicked. */
  onCite: (n: number) => void;
  /** Only numbers this returns true for become chips. */
  isCitation: (n: number) => boolean;
};

type Block =
  | { kind: "p"; lines: string[] }
  | { kind: "h"; level: number; text: string }
  | { kind: "ul" | "ol"; items: string[] }
  | { kind: "table"; lines: string[] };

const BULLET = /^\s*[-*•]\s+(.*)$/;
const NUMBERED = /^\s*\d+[.)]\s+(.*)$/;
const HEADING = /^(#{1,4})\s+(.*)$/;

function parseBlocks(text: string): Block[] {
  const blocks: Block[] = [];
  for (const line of text.split("\n")) {
    const last = blocks.at(-1);
    if (!line.trim()) {
      blocks.push({ kind: "p", lines: [] }); // a blank line ends the current block
      continue;
    }
    const heading = line.match(HEADING);
    const bullet = line.match(BULLET);
    const numbered = line.match(NUMBERED);
    if (heading) blocks.push({ kind: "h", level: heading[1].length, text: heading[2] });
    else if (line.trim().startsWith("|")) {
      if (last?.kind === "table") last.lines.push(line);
      else blocks.push({ kind: "table", lines: [line] });
    } else if (bullet || numbered) {
      const kind = bullet ? "ul" : "ol";
      const item = (bullet ?? numbered)![1];
      if (last?.kind === kind) last.items.push(item);
      else blocks.push({ kind, items: [item] });
    } else if (last?.kind === "p") last.lines.push(line);
    else blocks.push({ kind: "p", lines: [line] });
  }
  return blocks.filter((b) => b.kind !== "p" || b.lines.length > 0);
}

const INLINE = /(\*\*[^*]+\*\*|`[^`]+`|\[\d+\])/g;

function Inline({ text, onCite, isCitation }: { text: string } & Omit<Props, "text">) {
  const parts = text.split(INLINE);
  return (
    <>
      {parts.map((part, i) => {
        if (part.startsWith("**") && part.endsWith("**")) return <strong key={i}>{part.slice(2, -2)}</strong>;
        if (part.startsWith("`") && part.endsWith("`"))
          return (
            <code key={i} className="rounded bg-muted px-1 text-[0.9em]">
              {part.slice(1, -1)}
            </code>
          );
        const cite = part.match(/^\[(\d+)\]$/);
        if (cite && isCitation(Number(cite[1]))) {
          const n = Number(cite[1]);
          return (
            <button
              key={i}
              type="button"
              onClick={() => onCite(n)}
              className="mx-0.5 inline-flex h-4 min-w-4 -translate-y-0.5 items-center justify-center rounded bg-primary/10 px-1 align-middle text-[10px] font-semibold text-primary hover:bg-primary/20"
              aria-label={`Source ${n}`}
            >
              {n}
            </button>
          );
        }
        return <Fragment key={i}>{part}</Fragment>;
      })}
    </>
  );
}

export function AnswerMarkdown({ text, onCite, isCitation }: Props) {
  const inline = (t: string): ReactNode => <Inline text={t} onCite={onCite} isCitation={isCitation} />;
  // Some models write 【1】 or ［1］ while streaming; the server normalizes the final text the same way.
  const normalized = text
    .replace(/[【［〔]/g, "[")
    .replace(/[】］〕]/g, "]")
    .replace(/\[(\d{1,3})†[^\]\n]{0,30}\]/g, "[$1]"); // gpt-oss style [2†L1-L3]
  return (
    <div className="flex flex-col gap-2 text-sm leading-relaxed">
      {parseBlocks(normalized).map((block, i) => {
        switch (block.kind) {
          case "h":
            return (
              <p key={i} className="font-semibold">
                {inline(block.text)}
              </p>
            );
          case "ul":
            return (
              <ul key={i} className="ml-5 list-disc space-y-1">
                {block.items.map((item, j) => (
                  <li key={j}>{inline(item)}</li>
                ))}
              </ul>
            );
          case "ol":
            return (
              <ol key={i} className="ml-5 list-decimal space-y-1">
                {block.items.map((item, j) => (
                  <li key={j}>{inline(item)}</li>
                ))}
              </ol>
            );
          case "table":
            return <MarkdownTable key={i} markdown={block.lines.join("\n")} />;
          default:
            return <p key={i}>{block.lines.map((l, j) => <Fragment key={j}>{j > 0 && <br />}{inline(l)}</Fragment>)}</p>;
        }
      })}
    </div>
  );
}
