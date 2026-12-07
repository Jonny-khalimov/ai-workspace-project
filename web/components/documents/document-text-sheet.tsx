"use client";

import { TriangleAlert } from "lucide-react";
import { useState } from "react";

import { ChunkList } from "@/components/documents/chunk-list";
import { MarkdownTable } from "@/components/documents/markdown-table";
import { useDocumentData } from "@/components/documents/use-document-data";
import { Badge } from "@/components/ui/badge";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { type Block, type DocumentItem, getDocumentChunks, getDocumentText } from "@/lib/documents";

/** What the panel needs: a full DocumentItem (documents page) or a search result's document. */
export type SheetDocument = Pick<DocumentItem, "id" | "title"> & { chunk_count?: number | null };

type Props = {
  document: SheetDocument | null;
  getToken: () => Promise<string>;
  onClose: () => void;
  /** Open on the Chunks tab, scrolled to and highlighting this chunk (from a search result). */
  focusChunkId?: string | null;
};

export function DocumentTextSheet({ document, getToken, onClose, focusChunkId = null }: Props) {
  const documentId = document?.id ?? null;
  const text = useDocumentData(documentId, getDocumentText, getToken);
  const chunks = useDocumentData(documentId, getDocumentChunks, getToken);
  const wantedTab = focusChunkId ? "chunks" : "text";
  // The tab follows the latest opening (document + focused chunk) until the user clicks a tab.
  const openKey = `${documentId}:${focusChunkId}`;
  const [picked, setPicked] = useState<{ key: string; tab: string } | null>(null);
  const tab = picked?.key === openKey ? picked.tab : wantedTab;

  return (
    <Sheet open={document !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" className="w-full gap-0 sm:max-w-2xl data-[side=right]:sm:max-w-2xl">
        <SheetHeader className="border-b">
          <SheetTitle className="pr-8">{document?.title}</SheetTitle>
          <SheetDescription>
            {text.status === "ok"
              ? `${text.data.file_type.toUpperCase()} · ${text.data.blocks.length} blocks` +
                (text.data.page_count ? ` · ${text.data.page_count} pages` : "") +
                (document?.chunk_count != null ? ` · ${document.chunk_count} chunks` : "")
              : "Extracted text"}
          </SheetDescription>
        </SheetHeader>

        <Tabs
          value={tab}
          onValueChange={(value) => setPicked({ key: openKey, tab: String(value) })}
          className="min-h-0 flex-1 gap-0"
        >
          <TabsList className="mx-4 mt-3">
            <TabsTrigger value="text">Extracted text</TabsTrigger>
            <TabsTrigger value="chunks">
              Chunks{chunks.status === "ok" ? ` (${chunks.data.length})` : ""}
            </TabsTrigger>
          </TabsList>

          <TabsContent value="text" className="overflow-y-auto p-4">
            {text.status === "loading" && <p className="text-sm text-muted-foreground">Loading…</p>}
            {text.status === "error" && <p className="text-sm text-destructive">{text.message}</p>}
            {text.status === "ok" && (
              <div className="flex flex-col gap-3">
                {text.data.warnings.map((w) => (
                  <p key={w} className="flex gap-2 rounded-lg bg-amber-500/10 p-3 text-sm text-amber-700 dark:text-amber-400">
                    <TriangleAlert className="size-4 shrink-0" />
                    {w}
                  </p>
                ))}
                {text.data.blocks.map((block) => (
                  <BlockView key={block.order} block={block} />
                ))}
              </div>
            )}
          </TabsContent>

          <TabsContent value="chunks" className="overflow-y-auto p-4">
            {chunks.status === "loading" && <p className="text-sm text-muted-foreground">Loading…</p>}
            {chunks.status === "error" && <p className="text-sm text-destructive">{chunks.message}</p>}
            {chunks.status === "ok" && <ChunkList chunks={chunks.data} focusChunkId={focusChunkId} />}
          </TabsContent>
        </Tabs>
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
