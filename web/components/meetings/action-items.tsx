"use client";

import { Pencil, Plus, Trash2, TriangleAlert } from "lucide-react";
import { type FormEvent, useState } from "react";
import { toast } from "sonner";

import { useRecipients } from "@/components/chat/approval-card";
import { PersonInput } from "@/components/meetings/person-input";
import { type Sources, TimeRefs } from "@/components/meetings/time-refs";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { useI18n } from "@/lib/i18n";
import {
  type ActionFields,
  type ActionItem,
  addAction,
  deleteAction,
  formatMeetingDate,
  meetingError,
  memberLabel,
  seoulToday,
  toPerson,
  updateAction,
} from "@/lib/meetings";
import { cn } from "@/lib/utils";

type Props = { meetingId: string; items: ActionItem[]; sources: Sources; onChanged: () => Promise<void> };

/** The checklist under the minutes: tick off, edit owner / task / due date, add, delete. */
export function ActionItems({ meetingId, items, sources, onChanged }: Props) {
  const { t } = useI18n();
  const [editing, setEditing] = useState<string | "new" | null>(null);

  async function run(change: () => Promise<unknown>): Promise<boolean> {
    try {
      await change();
      await onChanged();
      return true;
    } catch (err) {
      toast.error(meetingError(err, t));
      return false;
    }
  }

  return (
    <div className="flex flex-col gap-2">
      {items.length === 0 && editing !== "new" && <p className="text-sm text-muted-foreground">{t("meetings.actions.empty")}</p>}
      <ul className="flex flex-col gap-1">
        {items.map((item) =>
          editing === item.id ? (
            <li key={item.id}>
              <ActionForm
                item={item}
                onCancel={() => setEditing(null)}
                onSave={async (fields) => (await run(() => updateAction(meetingId, item.id, fields))) && setEditing(null)}
              />
            </li>
          ) : (
            <ActionRow
              key={item.id}
              item={item}
              sources={sources}
              onToggle={(done) => run(() => updateAction(meetingId, item.id, { status: done ? "done" : "open" }))}
              onConfirmOwner={() =>
                void run(() => updateAction(meetingId, item.id, { owner_member_id: item.owner_member_id, owner_name: item.owner_name }))
              }
              onEdit={() => setEditing(item.id)}
              onDelete={() => void run(() => deleteAction(meetingId, item.id))}
            />
          ),
        )}
      </ul>
      {editing === "new" ? (
        <ActionForm
          onCancel={() => setEditing(null)}
          onSave={async (fields) => (await run(() => addAction(meetingId, fields))) && setEditing(null)}
        />
      ) : (
        <Button size="sm" variant="ghost" className="w-fit" onClick={() => setEditing("new")} data-testid="action-add">
          <Plus />
          {t("meetings.actions.add")}
        </Button>
      )}
    </div>
  );
}

type RowProps = {
  item: ActionItem;
  sources: Sources;
  onToggle: (done: boolean) => Promise<boolean>;
  onConfirmOwner: () => void;
  onEdit: () => void;
  onDelete: () => void;
};

function ActionRow({ item, sources, onToggle, onConfirmOwner, onEdit, onDelete }: RowProps) {
  const { t, locale } = useI18n();
  const [pending, setPending] = useState<boolean | null>(null); // show the tick at once, before the server answers
  const done = pending ?? item.status === "done";
  const overdue = !done && item.due_date !== null && item.due_date < seoulToday();
  return (
    <li className="flex items-start gap-3 rounded-lg border px-3 py-2 text-sm" data-testid="action-item" data-status={done ? "done" : "open"}>
      <Checkbox
        className="mt-0.5"
        checked={done}
        disabled={pending !== null}
        onCheckedChange={(checked) => {
          setPending(checked);
          void onToggle(checked).finally(() => setPending(null));
        }}
        aria-label={t("meetings.actions.done", { task: item.task })}
      />
      <div className="min-w-0 flex-1">
        <p className={cn("break-words", done && "text-muted-foreground line-through")}>
          {item.task}
          <TimeRefs refs={item.segment_refs} sources={sources} />
        </p>
        <p className="flex flex-wrap gap-x-3 text-xs text-muted-foreground">
          <span className="font-medium">{item.owner_name ?? t("meetings.actions.noOwner")}</span>
          {item.owner_name && !item.owner_confirmed && (
            <button
              type="button"
              onClick={onConfirmOwner}
              title={t("meetings.actions.checkOwnerHint")}
              aria-label={`${t("meetings.actions.checkOwner")}: ${t("meetings.actions.checkOwnerHint")}`}
              className="inline-flex items-center gap-1 rounded bg-warning-subtle px-1.5 font-medium text-warning-foreground ring-1 ring-warning-border hover:ring-warning"
              data-testid="action-check-owner"
            >
              <TriangleAlert className="size-3" />
              {t("meetings.actions.checkOwner")}
            </button>
          )}
          <span className={cn(overdue && "font-medium text-destructive")}>
            {item.due_date ? formatMeetingDate(item.due_date, locale) : t("meetings.actions.noDue")}
            {overdue && ` · ${t("meetings.actions.overdue")}`}
          </span>
        </p>
      </div>
      <Button size="icon-sm" variant="ghost" onClick={onEdit} aria-label={t("meetings.actions.edit")}>
        <Pencil />
      </Button>
      <Button size="icon-sm" variant="ghost" onClick={onDelete} aria-label={t("meetings.actions.remove")}>
        <Trash2 />
      </Button>
    </li>
  );
}

function ActionForm({ item, onSave, onCancel }: { item?: ActionItem; onSave: (fields: ActionFields) => Promise<unknown>; onCancel: () => void }) {
  const { t } = useI18n();
  const members = useRecipients();
  const linked = members.find((m) => m.user_id === item?.owner_member_id);
  const before = linked ? memberLabel(linked, members) : (item?.owner_name ?? "");
  const [task, setTask] = useState(item?.task ?? "");
  const [owner, setOwner] = useState<string | null>(null); // null = not touched
  const [due, setDue] = useState(item?.due_date ?? "");
  const [saving, setSaving] = useState(false);

  async function save(e: FormEvent) {
    e.preventDefault();
    setSaving(true);
    const person = owner === null ? { member_id: item?.owner_member_id ?? null, name: item?.owner_name ?? null } : toPerson(owner, members);
    await onSave({ task: task.trim(), owner_member_id: person?.member_id ?? null, owner_name: person?.name ?? null, due_date: due || null });
    setSaving(false);
  }

  return (
    <form onSubmit={(e) => void save(e)} className="flex flex-col gap-2 rounded-lg border border-primary/40 p-3" data-testid="action-form">
      <Input value={task} onChange={(e) => setTask(e.target.value)} maxLength={500} placeholder={t("meetings.actions.task")} aria-label={t("meetings.actions.task")} autoFocus required />
      <div className="flex flex-wrap gap-2">
        <div className="min-w-40 flex-1">
          <PersonInput value={owner ?? before} onChange={setOwner} placeholder={t("meetings.actions.owner")} aria-label={t("meetings.actions.owner")} />
        </div>
        <Input type="date" className="w-40" value={due} onChange={(e) => setDue(e.target.value)} aria-label={t("meetings.actions.due")} />
      </div>
      <div className="flex justify-end gap-2">
        <Button type="button" size="sm" variant="outline" onClick={onCancel} disabled={saving}>
          {t("common.cancel")}
        </Button>
        <Button type="submit" size="sm" disabled={saving || !task.trim()} data-testid="action-save">
          {t("common.save")}
        </Button>
      </div>
    </form>
  );
}
