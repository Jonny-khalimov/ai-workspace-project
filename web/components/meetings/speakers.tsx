"use client";

import { Link2, Pencil } from "lucide-react";
import { type FormEvent, useState } from "react";
import { toast } from "sonner";

import { useRecipients } from "@/components/chat/approval-card";
import { PersonInput } from "@/components/meetings/person-input";
import { speakerColor, speakersOf } from "@/components/meetings/transcript";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useI18n } from "@/lib/i18n";
import { changeSpeaker, meetingError, type MeetingDetail, toPerson } from "@/lib/meetings";
import { cn } from "@/lib/utils";

/** One chip per speaker: click to rename, link to a member, or merge with another speaker. */
export function Speakers({ meeting, onChanged }: { meeting: MeetingDetail; onChanged: () => Promise<void> }) {
  const { t } = useI18n();
  const speakers = speakersOf(meeting.segments);
  const linked = new Set(meeting.segments.filter((s) => s.speaker_member_id).map((s) => s.speaker_label));
  return (
    <section className="flex flex-col gap-2" aria-label={t("meetings.speakers.title")}>
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-sm font-medium">{t("meetings.speakers.title")}</span>
        {speakers.map((label) => (
          <SpeakerChip
            key={label}
            meetingId={meeting.id}
            label={label}
            others={speakers.filter((s) => s !== label)}
            linked={linked.has(label)}
            color={speakerColor(speakers, label)}
            onChanged={onChanged}
          />
        ))}
      </div>
      <p className="text-xs text-muted-foreground">
        {meeting.speaker_source && `${t(`meetings.speakers.source.${meeting.speaker_source}`)} `}
        {t("meetings.speakers.hint")}
      </p>
    </section>
  );
}

type ChipProps = {
  meetingId: string;
  label: string;
  others: string[];
  linked: boolean;
  color: string;
  onChanged: () => Promise<void>;
};

function SpeakerChip({ meetingId, label, others, linked, color, onChanged }: ChipProps) {
  const { t } = useI18n();
  const members = useRecipients();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [saving, setSaving] = useState(false);
  const person = toPerson(name, members);
  const merges = person !== null && others.includes(person.name);

  async function save(e: FormEvent) {
    e.preventDefault();
    if (!person) return;
    setSaving(true);
    try {
      await changeSpeaker(meetingId, label, person);
      setOpen(false);
      await onChanged();
      toast.success(t("meetings.speakers.saved"));
    } catch (err) {
      toast.error(meetingError(err, t));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) setName("");
      }}
    >
      <PopoverTrigger
        render={
          <Button variant="outline" size="sm" className={cn("rounded-full", color)} aria-label={t("meetings.speakers.rename", { name: label })} data-testid="speaker-chip" />
        }
      >
        {linked && <Link2 aria-label={t("meetings.speakers.linked")} />}
        {label}
        <Pencil className="opacity-60" />
      </PopoverTrigger>
      <PopoverContent align="start" className="w-72">
        <form onSubmit={(e) => void save(e)} className="flex flex-col gap-2">
          <Label htmlFor={`speaker-${label}`}>{t("meetings.speakers.name")}</Label>
          <PersonInput id={`speaker-${label}`} value={name} onChange={setName} placeholder={label} autoFocus data-testid="speaker-name" />
          {merges && <p className="text-xs text-amber-700 dark:text-amber-400">{t("meetings.speakers.merge", { name: person.name })}</p>}
          <Button type="submit" size="sm" disabled={!person || saving} data-testid="speaker-save">
            {t("common.save")}
          </Button>
        </form>
      </PopoverContent>
    </Popover>
  );
}
