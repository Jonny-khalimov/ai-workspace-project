"use client";

import { Pencil, Plus, Trash2 } from "lucide-react";
import { type ReactNode, useState } from "react";
import { toast } from "sonner";

import { type Sources, TimeRefs } from "@/components/meetings/time-refs";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { formatDateTime, useI18n } from "@/lib/i18n";
import { formatMeetingDate, getMinutesVersion, meetingError, type Minutes, type MinutesData, type MinutesVersion, saveMinutes } from "@/lib/meetings";

type Props = {
  meetingId: string;
  minutes: Minutes; // the latest version
  versions: MinutesVersion[];
  sources: Sources;
  /** The action-item checklist: it belongs between the decisions and the next meeting. */
  actions: ReactNode;
  onSaved: () => Promise<void>;
};

export function MinutesView({ meetingId, minutes, versions, sources, actions, onSaved }: Props) {
  const { t, locale } = useI18n();
  const [older, setOlder] = useState<Minutes | null>(null);
  // The version the form started from. A newer one (a colleague's, or a renamed speaker) makes the
  // server refuse the save, instead of silently overwriting it.
  const [editing, setEditing] = useState<Minutes | null>(null);
  const shown = older ?? minutes;

  const versionLabel = (v: MinutesVersion) =>
    `${t("meetings.minutes.version", { n: v.version })} · ${v.by_ai ? t("meetings.minutes.byAi") : (v.created_by_name ?? "-")} · ${formatDateTime(v.created_at, locale)}`;

  async function pickVersion(version: number) {
    if (version === minutes.version) return setOlder(null);
    try {
      setOlder(await getMinutesVersion(meetingId, version));
    } catch (err) {
      toast.error(meetingError(err, t));
    }
  }

  if (editing) {
    return (
      <MinutesForm
        data={editing.data}
        onCancel={() => setEditing(null)}
        onSave={async (data) => {
          const saved = await saveMinutes(meetingId, editing.version, data);
          await onSaved();
          setEditing(null);
          toast.success(t("meetings.minutes.saved", { n: saved.version }));
        }}
      />
    );
  }

  return (
    <div className="flex flex-col gap-5" data-testid="minutes" data-version={shown.version}>
      <div className="flex flex-wrap items-center gap-2">
        <Select
          items={Object.fromEntries(versions.map((v) => [String(v.version), versionLabel(v)]))}
          value={String(shown.version)}
          onValueChange={(v) => v && void pickVersion(Number(v))}
        >
          <SelectTrigger size="sm" className="max-w-full" aria-label={t("meetings.minutes.version", { n: shown.version })} data-testid="minutes-version">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {versions.map((v) => (
              <SelectItem key={v.version} value={String(v.version)}>
                {versionLabel(v)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {!older && (
          <Button size="sm" variant="outline" onClick={() => setEditing(minutes)} data-testid="minutes-edit">
            <Pencil />
            {t("meetings.minutes.edit")}
          </Button>
        )}
      </div>
      {older ? (
        <p className="text-sm text-amber-700 dark:text-amber-400">{t("meetings.minutes.oldVersion")}</p>
      ) : (
        shown.by_ai && <p className="text-xs text-muted-foreground">{t("meetings.minutes.check")}</p>
      )}
      <MinutesText data={shown.data} sources={sources} actions={actions} />
    </div>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h2 className="text-base font-semibold">{title}</h2>
      {children}
    </section>
  );
}

function MinutesText({ data, sources, actions }: { data: MinutesData; sources: Sources; actions: ReactNode }) {
  const { t, locale } = useI18n();
  const none = <p className="text-sm text-muted-foreground">{t("meetings.minutes.none")}</p>;
  const next = data.next_meeting;
  return (
    <>
      <Section title={t("meetings.minutes.overview")}>
        {data.overview ? <p className="text-sm leading-relaxed whitespace-pre-wrap">{data.overview}</p> : none}
      </Section>
      <Section title={t("meetings.minutes.attendees")}>{data.attendees.length ? <p className="text-sm">{data.attendees.join(", ")}</p> : none}</Section>
      <Section title={t("meetings.minutes.agenda")}>
        {data.agenda.length ? (
          <ol className="list-decimal pl-5 text-sm leading-relaxed">
            {data.agenda.map((item, i) => (
              <li key={i}>{item}</li>
            ))}
          </ol>
        ) : (
          none
        )}
      </Section>
      <Section title={t("meetings.minutes.discussion")}>
        {data.discussion.length
          ? data.discussion.map((topic, i) => (
              <div key={i} className="text-sm leading-relaxed">
                <h3 className="font-medium">
                  {topic.topic}
                  <TimeRefs refs={topic.refs} sources={sources} />
                </h3>
                <ul className="list-disc pl-5">
                  {topic.points.map((point, j) => (
                    <li key={j}>{point}</li>
                  ))}
                </ul>
              </div>
            ))
          : none}
      </Section>
      <Section title={t("meetings.minutes.decisions")}>
        {data.decisions.length ? (
          <ul className="list-disc pl-5 text-sm leading-relaxed" data-testid="decisions">
            {data.decisions.map((d, i) => (
              <li key={i}>
                {d.text}
                <TimeRefs refs={d.refs} sources={sources} />
              </li>
            ))}
          </ul>
        ) : (
          none
        )}
      </Section>
      <Section title={t("meetings.minutes.actions")}>{actions}</Section>
      <Section title={t("meetings.minutes.nextMeeting")}>
        {next ? (
          <p className="text-sm leading-relaxed">
            {next.date && (
              <span className="font-medium">
                {formatMeetingDate(next.date, locale)} {next.time}
                {" · "}
              </span>
            )}
            {next.text}
            <TimeRefs refs={next.refs} sources={sources} />
          </p>
        ) : (
          none
        )}
      </Section>
    </>
  );
}

// --- editing -----------------------------------------------------------------------------------

const lines = (text: string) => text.split("\n").map((x) => x.trim()).filter(Boolean);
const AREA = "w-full resize-y rounded-md border bg-transparent px-2.5 py-1.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50";

/** Lists are edited as text, one entry per line. Source times stay with their topic or decision. */
function MinutesForm({ data, onSave, onCancel }: { data: MinutesData; onSave: (data: MinutesData) => Promise<void>; onCancel: () => void }) {
  const { t } = useI18n();
  const [overview, setOverview] = useState(data.overview);
  const [attendees, setAttendees] = useState(data.attendees.join("\n"));
  const [agenda, setAgenda] = useState(data.agenda.join("\n"));
  const [topics, setTopics] = useState(() => data.discussion.map((d, i) => ({ key: i, topic: d.topic, points: d.points.join("\n"), refs: d.refs })));
  const [decisions, setDecisions] = useState(() => data.decisions.map((d, i) => ({ key: i, ...d })));
  const [next, setNext] = useState({
    text: data.next_meeting?.text ?? "",
    date: data.next_meeting?.date ?? "",
    time: data.next_meeting?.time ?? "",
  });
  const [saving, setSaving] = useState(false);

  async function save() {
    setSaving(true);
    try {
      await onSave({
        overview: overview.trim(),
        attendees: lines(attendees),
        agenda: lines(agenda),
        discussion: topics.filter((x) => x.topic.trim()).map(({ topic, points, refs }) => ({ topic: topic.trim(), points: lines(points), refs })),
        decisions: decisions.filter((d) => d.text.trim()).map(({ text, refs }) => ({ text: text.trim(), refs })),
        next_meeting:
          next.text.trim() || next.date
            ? { text: next.text.trim(), date: next.date || null, time: next.time || null, refs: data.next_meeting?.refs ?? [] }
            : null,
      });
    } catch (err) {
      toast.error(meetingError(err, t), { duration: 10_000 });
      setSaving(false); // the form stays open: nothing the user typed is lost
    }
  }

  const changeTopic = (key: number, change: Partial<(typeof topics)[number]>) =>
    setTopics((all) => all.map((x) => (x.key === key ? { ...x, ...change } : x)));
  const onePerLine = t("meetings.minutes.onePerLine");

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
      className="flex flex-col gap-5"
      data-testid="minutes-form"
    >
      <Section title={t("meetings.minutes.overview")}>
        <textarea className={AREA} rows={4} maxLength={4000} value={overview} onChange={(e) => setOverview(e.target.value)} aria-label={t("meetings.minutes.overview")} data-testid="minutes-overview" />
      </Section>
      <Section title={`${t("meetings.minutes.attendees")} (${onePerLine})`}>
        <textarea className={AREA} rows={3} value={attendees} onChange={(e) => setAttendees(e.target.value)} aria-label={t("meetings.minutes.attendees")} />
      </Section>
      <Section title={`${t("meetings.minutes.agenda")} (${onePerLine})`}>
        <textarea className={AREA} rows={3} value={agenda} onChange={(e) => setAgenda(e.target.value)} aria-label={t("meetings.minutes.agenda")} />
      </Section>
      <Section title={t("meetings.minutes.discussion")}>
        {topics.map((x) => (
          <div key={x.key} className="flex flex-col gap-2 rounded-lg border p-3">
            <div className="flex gap-2">
              <Input value={x.topic} maxLength={300} onChange={(e) => changeTopic(x.key, { topic: e.target.value })} aria-label={t("meetings.minutes.topic")} placeholder={t("meetings.minutes.topic")} />
              <RemoveButton onClick={() => setTopics((all) => all.filter((y) => y.key !== x.key))} />
            </div>
            <textarea className={AREA} rows={3} value={x.points} onChange={(e) => changeTopic(x.key, { points: e.target.value })} aria-label={t("meetings.minutes.points")} placeholder={t("meetings.minutes.points")} />
          </div>
        ))}
        <AddButton label={t("meetings.minutes.addTopic")} onClick={() => setTopics((all) => [...all, { key: nextKey(all), topic: "", points: "", refs: [] }])} />
      </Section>
      <Section title={t("meetings.minutes.decisions")}>
        {decisions.map((d) => (
          <div key={d.key} className="flex gap-2">
            <Input
              value={d.text}
              maxLength={1000}
              onChange={(e) => setDecisions((all) => all.map((y) => (y.key === d.key ? { ...y, text: e.target.value } : y)))}
              aria-label={t("meetings.minutes.decisions")}
            />
            <RemoveButton onClick={() => setDecisions((all) => all.filter((y) => y.key !== d.key))} />
          </div>
        ))}
        <AddButton label={t("meetings.minutes.addDecision")} onClick={() => setDecisions((all) => [...all, { key: nextKey(all), text: "", refs: [] }])} />
      </Section>
      <Section title={t("meetings.minutes.nextMeeting")}>
        <Input value={next.text} maxLength={500} onChange={(e) => setNext({ ...next, text: e.target.value })} aria-label={t("meetings.minutes.nextMeeting")} />
        <div className="flex gap-2">
          <Input type="date" className="w-44" value={next.date} onChange={(e) => setNext({ ...next, date: e.target.value })} aria-label={t("meetings.minutes.date")} />
          <Input type="time" className="w-32" value={next.time} onChange={(e) => setNext({ ...next, time: e.target.value })} aria-label={t("meetings.minutes.time")} />
        </div>
      </Section>
      <div className="sticky bottom-0 flex justify-end gap-2 border-t bg-background py-3">
        <Button type="button" variant="outline" onClick={onCancel} disabled={saving}>
          {t("common.cancel")}
        </Button>
        <Button type="submit" disabled={saving} data-testid="minutes-save">
          {t("meetings.minutes.save")}
        </Button>
      </div>
    </form>
  );
}

const nextKey = (all: { key: number }[]) => Math.max(-1, ...all.map((x) => x.key)) + 1;

function AddButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <Button type="button" size="sm" variant="ghost" className="w-fit" onClick={onClick}>
      <Plus />
      {label}
    </Button>
  );
}

function RemoveButton({ onClick }: { onClick: () => void }) {
  const { t } = useI18n();
  return (
    <Button type="button" size="icon" variant="ghost" onClick={onClick} aria-label={t("meetings.minutes.remove")}>
      <Trash2 />
    </Button>
  );
}
