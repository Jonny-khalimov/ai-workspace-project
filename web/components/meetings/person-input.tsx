"use client";

import { useId } from "react";

import { useRecipients } from "@/components/chat/approval-card";
import { Input } from "@/components/ui/input";
import { memberLabel } from "@/lib/meetings";

type Props = Omit<React.ComponentProps<typeof Input>, "value" | "onChange" | "list"> & {
  value: string;
  onChange: (value: string) => void;
};

/**
 * A name field that suggests the organization's members. Any other name is fine too (guests).
 * `toPerson` (lib/meetings) turns the text into a member or a plain name when it is saved.
 */
export function PersonInput({ value, onChange, ...props }: Props) {
  const members = useRecipients();
  const listId = useId();
  return (
    <>
      <Input {...props} list={listId} maxLength={60} autoComplete="off" value={value} onChange={(e) => onChange(e.target.value)} />
      <datalist id={listId}>
        {members.map((m) => (
          <option key={m.user_id} value={memberLabel(m, members)} />
        ))}
      </datalist>
    </>
  );
}
