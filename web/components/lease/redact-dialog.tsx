"use client";

import { ChevronLeft, ChevronRight, Hand, Minus, Plus, SquarePen, Trash2, Undo2 } from "lucide-react";
import { type PointerEvent, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { useI18n } from "@/lib/i18n";
import { type Box, boxFrom, type Page } from "@/lib/lease/pages";
import { cn } from "@/lib/utils";

const percent = (n: number) => `${n * 100}%`;

/** The page with its boxes. `width` = pixels of the preview (a small one is enough for a thumbnail). */
export function PageCanvas({ page, width, className }: { page: Page; width?: number; className?: string }) {
  const ref = useRef<HTMLCanvasElement>(null);
  const { canvas: source } = page;
  useEffect(() => {
    const canvas = ref.current;
    const context = canvas?.getContext("2d");
    if (!canvas || !context) return;
    canvas.width = Math.min(width ?? source.width, source.width);
    canvas.height = Math.round((source.height * canvas.width) / source.width);
    context.imageSmoothingQuality = "high";
    context.drawImage(source, 0, 0, canvas.width, canvas.height);
  }, [source, width]);
  return (
    <div className={cn("relative", className)}>
      <canvas ref={ref} className="block h-auto w-full" />
      {page.boxes.map((box, i) => (
        <BoxView key={i} box={box} />
      ))}
    </div>
  );
}

function BoxView({ box, draft = false }: { box: Box; draft?: boolean }) {
  return (
    <div
      className={cn("pointer-events-none absolute bg-redact", draft && "opacity-60")}
      style={{ left: percent(box.x), top: percent(box.y), width: percent(box.width), height: percent(box.height) }}
      data-testid={draft ? undefined : "redaction-box"}
    />
  );
}

type Point = { x: number; y: number };
const ZOOMS = [1, 1.75, 2.5, 3.5];

/**
 * Full-screen editor: draw black boxes with a finger, pen or mouse.
 * "Draw" and "Move" are separate modes, because on a phone one finger can either draw or scroll.
 */
export function RedactDialog({
  pages,
  index,
  onIndex,
  onBoxes,
  onClose,
}: {
  pages: Page[];
  index: number;
  onIndex: (index: number) => void;
  onBoxes: (pageId: string, boxes: Box[]) => void;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const [mode, setMode] = useState<"draw" | "move">("draw");
  const [zoom, setZoom] = useState(0);
  const [drag, setDrag] = useState<{ from: Point; to: Point } | null>(null);
  const page = pages[index];
  const last = index === pages.length - 1;

  const pointIn = (event: PointerEvent<HTMLDivElement>): Point => {
    const rect = event.currentTarget.getBoundingClientRect();
    return { x: (event.clientX - rect.left) / rect.width, y: (event.clientY - rect.top) / rect.height };
  };

  const start = (event: PointerEvent<HTMLDivElement>) => {
    if (mode !== "draw" || !event.isPrimary || event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId); // keeps the drag when the finger leaves the page
    const from = pointIn(event);
    setDrag({ from, to: from });
  };
  const move = (event: PointerEvent<HTMLDivElement>) => {
    if (drag && event.isPrimary) setDrag({ from: drag.from, to: pointIn(event) });
  };
  const end = (event: PointerEvent<HTMLDivElement>) => {
    if (!drag || !event.isPrimary) return;
    const box = boxFrom(drag.from, pointIn(event));
    setDrag(null);
    if (box) onBoxes(page.id, [...page.boxes, box]);
  };

  const draft = drag ? boxFrom(drag.from, drag.to) : null;
  const go = (next: number) => {
    setDrag(null);
    onIndex(next);
  };

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        className="top-0 left-0 flex h-dvh w-full max-w-none translate-x-0 translate-y-0 flex-col gap-3 rounded-none p-3 sm:max-w-none"
        data-testid="redact-dialog"
      >
        <div className="pr-8">
          <DialogTitle>
            {t("lease.redact.title")} · {t("lease.redact.page", { n: index + 1, total: pages.length })}
          </DialogTitle>
          <DialogDescription className="mt-1 text-xs">{t("lease.redact.hint")}</DialogDescription>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="flex rounded-lg border p-0.5" role="group">
            <Button size="sm" variant={mode === "draw" ? "default" : "ghost"} aria-pressed={mode === "draw"} onClick={() => setMode("draw")}>
              <SquarePen /> {t("lease.redact.draw")}
            </Button>
            <Button size="sm" variant={mode === "move" ? "default" : "ghost"} aria-pressed={mode === "move"} onClick={() => setMode("move")}>
              <Hand /> {t("lease.redact.move")}
            </Button>
          </div>
          <Button size="icon" variant="outline" aria-label={t("lease.redact.zoomOut")} disabled={zoom === 0} onClick={() => setZoom(zoom - 1)}>
            <Minus />
          </Button>
          <Button size="icon" variant="outline" aria-label={t("lease.redact.zoomIn")} disabled={zoom === ZOOMS.length - 1} onClick={() => setZoom(zoom + 1)}>
            <Plus />
          </Button>
          <Button variant="outline" disabled={!page.boxes.length} onClick={() => onBoxes(page.id, page.boxes.slice(0, -1))} data-testid="redact-undo">
            <Undo2 /> {t("lease.redact.undo")}
          </Button>
          <Button variant="outline" disabled={!page.boxes.length} onClick={() => onBoxes(page.id, [])}>
            <Trash2 /> {t("lease.redact.clear")}
          </Button>
        </div>

        <div className="min-h-0 flex-1 overflow-auto rounded-lg bg-muted p-2" key={page.id}>
          <div className="mx-auto max-w-3xl">
            <div
              role="img"
              aria-label={t("lease.redact.area", { n: index + 1 })}
              className={cn("relative select-none", mode === "draw" ? "cursor-crosshair touch-none" : "cursor-default")}
              style={{ width: percent(ZOOMS[zoom]) }}
              onPointerDown={start}
              onPointerMove={move}
              onPointerUp={end}
              onPointerCancel={() => setDrag(null)}
              data-testid="redact-area"
            >
              <PageCanvas page={page} />
              {draft && <BoxView box={draft} draft />}
            </div>
          </div>
        </div>

        <div className="flex justify-between gap-2">
          <Button size="lg" variant="outline" disabled={index === 0} onClick={() => go(index - 1)}>
            <ChevronLeft /> {t("lease.redact.previous")}
          </Button>
          <Button size="lg" onClick={() => (last ? onClose() : go(index + 1))} data-testid="redact-next">
            {last ? t("lease.redact.done") : t("lease.redact.next")} {!last && <ChevronRight />}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
