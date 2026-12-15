"use client";

import { X } from "lucide-react";
import { type KeyboardEvent, useState } from "react";

import { useRecipients } from "@/components/chat/approval-card";
import { PersonInput } from "@/components/meetings/person-input";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/lib/i18n";
import { type Participant, toPerson } from "@/lib/meetings";

type Props = { id: string; value: Participant[]; onChange: (next: Participant[]) => void; disabled?: boolean };

export function ParticipantsField({ id, value, onChange, disabled }: Props) {
  const { t } = useI18n();
  const members = useRecipients();
  const [draft, setDraft] = useState("");

  function add() {
    const person = toPerson(draft, members);
    setDraft("");
    if (!person) return;
    const known = value.some((p) => (person.member_id ? p.member_id === person.member_id : !p.member_id && p.name === person.name));
    if (!known) onChange([...value, person]);
  }

  function onKeyDown(e: KeyboardEvent) {
    // isComposing: this Enter only finishes a Korean syllable.
    if ((e.key === "Enter" || e.key === ",") && !e.nativeEvent.isComposing) {
      e.preventDefault();
      add();
    }
  }

  return (
    <div className="flex flex-col gap-2">
      {value.length > 0 && (
        <ul className="flex flex-wrap gap-1.5">
          {value.map((p) => (
            <li key={p.member_id ?? `name:${p.name}`}>
              <Badge variant={p.member_id ? "secondary" : "outline"} className="h-7 gap-1.5 text-sm" data-testid="participant">
                {p.name}
                <span className="text-xs font-normal text-muted-foreground">{t(p.member_id ? "meetings.form.member" : "meetings.form.guest")}</span>
                <button
                  type="button"
                  disabled={disabled}
                  aria-label={t("meetings.form.removeParticipant", { name: p.name })}
                  onClick={() => onChange(value.filter((x) => x !== p))}
                >
                  <X className="size-3.5" />
                </button>
              </Badge>
            </li>
          ))}
        </ul>
      )}
      <div className="flex gap-2">
        <PersonInput
          id={id}
          value={draft}
          onChange={setDraft}
          onKeyDown={onKeyDown}
          onBlur={add}
          placeholder={t("meetings.form.participantPlaceholder")}
          disabled={disabled}
          data-testid="participant-input"
        />
        <Button type="button" variant="outline" onClick={add} disabled={disabled || !draft.trim()}>
          {t("meetings.form.addParticipant")}
        </Button>
      </div>
    </div>
  );
}
