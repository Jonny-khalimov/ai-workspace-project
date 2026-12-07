"use client";

import { MessageSquarePlus, MoreHorizontal, Pencil, Search, Trash2 } from "lucide-react";
import { type KeyboardEvent, useRef, useState } from "react";

import { RowsSkeleton } from "@/components/shell/skeletons";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import type { Conversation } from "@/lib/chat";
import { type DayGroup, dayGroup, useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";

const GROUPS: DayGroup[] = ["today", "yesterday", "last7", "older"];
const GROUP_LABEL = { today: "dates.today", yesterday: "dates.yesterday", last7: "dates.last7", older: "dates.older" } as const;

type Props = {
  conversations: Conversation[] | null; // null = loading
  activeId: string | null;
  disabled: boolean;
  onNew: () => void;
  onOpen: (id: string) => void;
  onRename: (id: string, title: string) => Promise<void>;
  onDelete: (id: string) => Promise<void>;
};

export function ConversationList({ conversations, activeId, disabled, onNew, onOpen, onRename, onDelete }: Props) {
  const { t } = useI18n();
  const [filter, setFilter] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<Conversation | null>(null);
  const [deleting, setDeleting] = useState(false);

  const needle = filter.trim().toLowerCase();
  const visible = (conversations ?? []).filter((c) => !needle || (c.title ?? "").toLowerCase().includes(needle));
  const now = new Date();
  const grouped = GROUPS.map((g) => ({ group: g, items: visible.filter((c) => dayGroup(c.updated_at, now) === g) })).filter(
    (g) => g.items.length > 0,
  );

  async function confirmDelete() {
    if (!confirming) return;
    setDeleting(true);
    try {
      await onDelete(confirming.id);
      setConfirming(null);
    } finally {
      setDeleting(false);
    }
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <Button variant="outline" onClick={onNew} disabled={disabled}>
        <MessageSquarePlus />
        {t("chat.newChat")}
      </Button>
      <div className="relative">
        <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
        <Input
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder={t("chat.searchConversations")}
          aria-label={t("chat.searchConversations")}
          className="h-8 pl-8 text-sm"
        />
      </div>

      <nav className="-mx-1 flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-1" aria-label={t("chat.conversations")}>
        {conversations === null && <RowsSkeleton rows={6} />}
        {conversations?.length === 0 && <p className="px-2 text-xs text-muted-foreground">{t("chat.noConversations")}</p>}
        {conversations && conversations.length > 0 && visible.length === 0 && (
          <p className="px-2 text-xs text-muted-foreground">{t("chat.noMatches")}</p>
        )}
        {grouped.map(({ group, items }) => (
          <section key={group} className="flex flex-col gap-0.5">
            <h3 className="px-2 pb-1 text-[11px] font-medium text-muted-foreground">{t(GROUP_LABEL[group])}</h3>
            {items.map((c) =>
              editing === c.id ? (
                <RenameInput
                  key={c.id}
                  initial={c.title ?? ""}
                  onCancel={() => setEditing(null)}
                  onSave={async (title) => {
                    setEditing(null);
                    if (title && title !== c.title) await onRename(c.id, title);
                  }}
                />
              ) : (
                <div
                  key={c.id}
                  className={cn(
                    "group flex items-center gap-1 rounded-md pr-1 text-sm hover:bg-muted",
                    c.id === activeId && "bg-muted font-medium",
                  )}
                >
                  <button
                    type="button"
                    className="min-w-0 flex-1 truncate px-2 py-1.5 text-left"
                    onClick={() => onOpen(c.id)}
                    onDoubleClick={() => setEditing(c.id)}
                    disabled={disabled}
                    title={c.title ?? ""}
                    aria-current={c.id === activeId ? "true" : undefined}
                  >
                    {c.title || t("chat.untitled")}
                  </button>
                  <DropdownMenu>
                    <DropdownMenuTrigger
                      render={
                        <Button
                          size="icon-xs"
                          variant="ghost"
                          className="opacity-60 group-hover:opacity-100 focus-visible:opacity-100"
                          aria-label={`${t("chat.actions")}: ${c.title ?? t("chat.untitled")}`}
                          disabled={disabled}
                        />
                      }
                    >
                      <MoreHorizontal />
                    </DropdownMenuTrigger>
                    <DropdownMenuContent align="end" className="w-40">
                      <DropdownMenuItem onClick={() => setEditing(c.id)}>
                        <Pencil />
                        {t("common.rename")}
                      </DropdownMenuItem>
                      <DropdownMenuItem variant="destructive" onClick={() => setConfirming(c)}>
                        <Trash2 />
                        {t("common.delete")}
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                </div>
              ),
            )}
          </section>
        ))}
      </nav>

      <AlertDialog open={confirming !== null} onOpenChange={(open) => !open && !deleting && setConfirming(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("chat.deleteTitle")}</AlertDialogTitle>
            <AlertDialogDescription>
              {t("chat.deleteBody", { title: confirming?.title ?? t("chat.untitled") })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleting}>{t("common.cancel")}</AlertDialogCancel>
            <Button variant="destructive" onClick={() => void confirmDelete()} disabled={deleting}>
              {t("common.delete")}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

function RenameInput({
  initial,
  onSave,
  onCancel,
}: {
  initial: string;
  onSave: (title: string) => Promise<void>;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const [value, setValue] = useState(initial);
  const done = useRef(false); // Enter, then the blur that follows, must save only once
  const finish = (save: boolean) => {
    if (done.current) return;
    done.current = true;
    if (save) void onSave(value.trim());
    else onCancel();
  };
  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.nativeEvent.isComposing) return; // Korean IME still building a syllable
    if (e.key === "Enter") finish(true);
    if (e.key === "Escape") finish(false);
  }
  return (
    <Input
      autoFocus
      value={value}
      maxLength={100}
      onChange={(e) => setValue(e.target.value)}
      onKeyDown={onKeyDown}
      onBlur={() => finish(true)}
      aria-label={t("chat.renameLabel")}
      className="h-8 text-sm"
    />
  );
}
