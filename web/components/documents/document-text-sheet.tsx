"use client";

import { TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { type Block, type DocumentItem, getDocumentText, type ParsedDocument, parseMarkdownTable } from "@/lib/documents";

type Props = {
  document: DocumentItem | null;
  getToken: () => Promise<string>;
  onClose: () => void;
};

type State = { status: "loading" } | { status: "error"; message: string } | { status: "ok"; parsed: ParsedDocument };
type Loaded = { documentId: string } & State;

export function DocumentTextSheet({ document, getToken, onClose }: Props) {
  // The result is remembered per document id; for any other document we are "loading".
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const state: State = loaded && loaded.documentId === document?.id ? loaded : { status: "loading" };

  useEffect(() => {
    if (!document) return;
    let cancelled = false;
    const documentId = document.id;
    getToken()
      .then((token) => getDocumentText(token, documentId))
      .then((parsed) => !cancelled && setLoaded({ documentId, status: "ok", parsed }))
      .catch((err: unknown) => {
        if (!cancelled) {
          setLoaded({ documentId, status: "error", message: err instanceof Error ? err.message : "Failed to load." });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [document, getToken]);

  return (
    <Sheet open={document !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" className="w-full gap-0 sm:max-w-2xl data-[side=right]:sm:max-w-2xl">
        <SheetHeader className="border-b">
          <SheetTitle className="pr-8">{document?.title}</SheetTitle>
          <SheetDescription>
            {state.status === "ok"
              ? `${state.parsed.file_type.toUpperCase()} · ${state.parsed.blocks.length} blocks` +
                (state.parsed.page_count ? ` · ${state.parsed.page_count} pages` : "")
              : "Extracted text"}
          </SheetDescription>
        </SheetHeader>
        <div className="flex-1 overflow-y-auto p-4">
          {state.status === "loading" && <p className="text-sm text-muted-foreground">Loading…</p>}
          {state.status === "error" && <p className="text-sm text-destructive">{state.message}</p>}
          {state.status === "ok" && (
            <div className="flex flex-col gap-3">
              {state.parsed.warnings.map((w) => (
                <p key={w} className="flex gap-2 rounded-lg bg-amber-500/10 p-3 text-sm text-amber-700 dark:text-amber-400">
                  <TriangleAlert className="size-4 shrink-0" />
                  {w}
                </p>
              ))}
              {state.parsed.blocks.map((block) => (
                <BlockView key={block.order} block={block} />
              ))}
            </div>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}

function BlockView({ block }: { block: Block }) {
  return (
    <div className="group flex gap-3">
      <div className="w-12 shrink-0 pt-0.5 text-right">
        {block.page_number != null && (
          <Badge variant="outline" className="text-[10px]">
            p.{block.page_number}
          </Badge>
        )}
      </div>
      <div className="min-w-0 flex-1">
        {block.type === "heading" && <h3 className="text-base font-semibold">{block.text}</h3>}
        {block.type === "paragraph" && <p className="text-sm leading-relaxed whitespace-pre-wrap">{block.text}</p>}
        {block.type === "list" && <p className="border-l-2 pl-3 text-sm leading-relaxed">{block.text}</p>}
        {block.type === "table" && <MarkdownTable markdown={block.text} />}
        {block.type !== "heading" && block.section_title && (
          <p className="mt-0.5 hidden text-xs text-muted-foreground group-hover:block">§ {block.section_title}</p>
        )}
      </div>
    </div>
  );
}

function MarkdownTable({ markdown }: { markdown: string }) {
  const [header, ...rows] = parseMarkdownTable(markdown);
  if (!header) return null;
  return (
    <div className="overflow-x-auto rounded-lg border">
      <table className="w-full text-xs">
        <thead className="bg-muted">
          <tr>
            {header.map((cell, i) => (
              <th key={i} className="px-2 py-1.5 text-left font-medium">
                {cell}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, r) => (
            <tr key={r} className="border-t">
              {row.map((cell, c) => (
                <td key={c} className="px-2 py-1.5 align-top">
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
