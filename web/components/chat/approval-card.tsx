"use client";

import { CalendarDays, Download, Mail, Paperclip, TriangleAlert, X } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { type ActionOut, type Approval, type CalendarPayload, type EmailPayload, type Recipient, downloadIcs, listRecipients } from "@/lib/agent";
import { errorMessage } from "@/lib/api";
import { useI18n } from "@/lib/i18n";

export type ApprovalState = {
  status: "pending" | "submitting" | "executed" | "failed" | "rejected" | "expired";
  time?: string; // when it was executed
  demo?: boolean; // EMAIL_PROVIDER=demo: approved, but no mail actually left the server
  error?: string | null;
};

export const timeOf = (iso: string | null | undefined, locale: string) =>
  new Date(iso ?? Date.now()).toLocaleTimeString(locale === "ko" ? "ko-KR" : "en-US", { hour: "2-digit", minute: "2-digit" });

/** The card's state for an action loaded from the server. */
export function stateFromAction(a: ActionOut, locale: string): ApprovalState {
  switch (a.status) {
    case "executed":
      return { status: "executed", time: timeOf(a.executed_at, locale), demo: a.result?.provider === "demo" };
    case "failed":
      return { status: "failed", error: a.error };
    case "rejected":
      return { status: "rejected" };
    case "expired":
      return { status: "expired" };
    case "approved": // approved but not executed (the stream was cut): nothing more to do here
      return { status: "failed", error: a.error };
    default:
      return { status: "pending" };
  }
}

type Props = {
  approval: Approval;
  state: ApprovalState;
  /** Throws (with the server's message) if the edited payload is refused, e.g. an outside address. */
  onApprove: (edited: EmailPayload | CalendarPayload, acknowledgeRisk: boolean) => Promise<void>;
  onReject: () => void;
};

// One request per page: the org members do not change while the chat is open.
let recipientsPromise: Promise<Recipient[]> | null = null;
export function loadRecipients(): Promise<Recipient[]> {
  recipientsPromise ??= listRecipients().catch(() => {
    recipientsPromise = null;
    return [];
  });
  return recipientsPromise;
}

/** The members, or [] until the list has loaded. */
export function useRecipients(): Recipient[] {
  const [list, setList] = useState<Recipient[]>([]);
  useEffect(() => {
    void loadRecipients().then(setList);
  }, []);
  return list;
}

function useCountdown(expiresAt: string): number {
  const [left, setLeft] = useState(() => new Date(expiresAt).getTime() - Date.now());
  useEffect(() => {
    const timer = setInterval(() => setLeft(new Date(expiresAt).getTime() - Date.now()), 1000);
    return () => clearInterval(timer);
  }, [expiresAt]);
  return left;
}

/** "2026-12-15T15:00:00+09:00" <-> the value of <input type="datetime-local"> (Korean time). */
function toLocalInput(iso: string): string {
  const d = new Date(new Date(iso).getTime() + 9 * 3600_000);
  return d.toISOString().slice(0, 16);
}
function fromLocalInput(value: string): string {
  return `${value}:00+09:00`;
}

function RecipientField({ label, value, onChange, recipients, disabled }: {
  label: string;
  value: string[];
  onChange: (next: string[]) => void;
  recipients: Recipient[];
  disabled: boolean;
}) {
  const { t } = useI18n();
  const [draft, setDraft] = useState("");
  const known = new Set(recipients.map((r) => r.email.toLowerCase()));
  const add = (address: string) => {
    const a = address.trim().toLowerCase();
    if (a && !value.includes(a)) onChange([...value, a]);
    setDraft("");
  };
  const listId = `recipients-${label}`;
  return (
    <div className="flex flex-col gap-1">
      <span className="text-xs font-medium text-muted-foreground">{label}</span>
      <div className="flex flex-wrap items-center gap-1 rounded-md border px-2 py-1.5">
        {value.map((a) => (
          <span
            key={a}
            className={
              known.has(a) || recipients.length === 0
                ? "inline-flex items-center gap-1 rounded-full bg-primary/10 px-2 py-0.5 text-xs"
                : "inline-flex items-center gap-1 rounded-full bg-destructive/15 px-2 py-0.5 text-xs text-destructive"
            }
            title={known.has(a) ? undefined : t("agent.onlyOrg")}
          >
            {a}
            {!disabled && (
              <button type="button" aria-label={`${a} ×`} onClick={() => onChange(value.filter((x) => x !== a))}>
                <X className="size-3" />
              </button>
            )}
          </span>
        ))}
        {!disabled && (
          <input
            list={listId}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if ((e.key === "Enter" || e.key === ",") && !e.nativeEvent.isComposing) {
                e.preventDefault();
                add(draft);
              }
            }}
            onBlur={() => draft && add(draft)}
            placeholder={t("agent.addRecipient")}
            aria-label={t("agent.addRecipient")}
            className="min-w-40 flex-1 bg-transparent text-xs outline-none"
          />
        )}
        {/* The picker suggests ONLY organization members (the server enforces the same rule). */}
        <datalist id={listId}>
          {recipients
            .filter((r) => !value.includes(r.email.toLowerCase()))
            .map((r) => (
              <option key={r.user_id} value={r.email}>
                {r.full_name ?? r.email}
                {r.is_me ? ` (${t("agent.me")})` : ""}
              </option>
            ))}
        </datalist>
      </div>
    </div>
  );
}

function formatLeft(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/** Email / calendar approval: editable fields, org-only recipient picker, countdown, result. */
export function ApprovalCard({ approval, state, onApprove, onReject }: Props) {
  const { t } = useI18n();
  const recipients = useRecipients();
  const left = useCountdown(approval.expires_at);
  const isEmail = approval.type === "send_email";
  const [email, setEmail] = useState<EmailPayload>(() => approval.payload as EmailPayload);
  const [event, setEvent] = useState<CalendarPayload>(() => approval.payload as CalendarPayload);
  const [error, setError] = useState<string | null>(null);
  // Step 11: the run read suspicious document text -> the user must confirm they saw the warning.
  const risk = approval.risk && (approval.risk.flagged_sources > 0 || approval.risk.unscanned_sources > 0) ? approval.risk : null;
  const [riskAccepted, setRiskAccepted] = useState(false);
  // Any edit clears the last server error (e.g. after removing a blocked address).
  const changeEmail = (next: EmailPayload) => {
    setEmail(next);
    setError(null);
  };
  const changeEvent = (next: CalendarPayload) => {
    setEvent(next);
    setError(null);
  };
  const expired = state.status === "expired" || (state.status === "pending" && left <= 0);
  const editable = state.status === "pending" && !expired;
  const busy = state.status === "submitting";

  async function approve() {
    setError(null);
    try {
      await onApprove(isEmail ? email : event, riskAccepted);
    } catch (err) {
      setError(errorMessage(err, t("common.unknownError")));
    }
  }

  async function download() {
    try {
      await downloadIcs(approval.action_id);
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    }
  }

  return (
    <section className="flex flex-col gap-3 rounded-xl border-2 border-primary/30 bg-card p-4" aria-label={isEmail ? t("agent.approvalEmail") : t("agent.approvalCalendar")}>
      <header className="flex items-center gap-2 text-sm font-semibold">
        {isEmail ? <Mail className="size-4 text-primary" /> : <CalendarDays className="size-4 text-primary" />}
        {isEmail ? t("agent.approvalEmail") : t("agent.approvalCalendar")}
        {state.status === "pending" && !expired && (
          <span className="ml-auto text-xs font-normal tabular-nums text-muted-foreground">
            {t("agent.expiresIn", { time: formatLeft(left) })}
          </span>
        )}
      </header>

      {isEmail ? (
        <div className="flex flex-col gap-2">
          <RecipientField label={t("agent.to")} value={email.to} onChange={(to) => changeEmail({ ...email, to })} recipients={recipients} disabled={!editable} />
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted-foreground">{t("agent.subject")}</span>
            <Input value={email.subject} onChange={(e) => changeEmail({ ...email, subject: e.target.value })} disabled={!editable} maxLength={200} />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted-foreground">{t("agent.body")}</span>
            <textarea
              value={email.body}
              onChange={(e) => changeEmail({ ...email, body: e.target.value })}
              disabled={!editable}
              rows={6}
              className="w-full resize-y rounded-md border bg-transparent px-2.5 py-1.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50 disabled:opacity-70"
            />
          </label>
          {email.attach_report_id && (
            <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
              <Paperclip className="size-3.5" />
              {t("agent.attachment")}: {email.attach_report_title ?? "report"}.docx
            </p>
          )}
        </div>
      ) : (
        <div className="flex flex-col gap-2">
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted-foreground">{t("agent.eventTitle")}</span>
            <Input value={event.title} onChange={(e) => changeEvent({ ...event, title: e.target.value })} disabled={!editable} />
          </label>
          <div className="grid gap-2 sm:grid-cols-2">
            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-muted-foreground">{t("agent.start")} (KST)</span>
              <Input type="datetime-local" value={toLocalInput(event.start)} onChange={(e) => changeEvent({ ...event, start: fromLocalInput(e.target.value) })} disabled={!editable} />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-muted-foreground">{t("agent.end")} (KST)</span>
              <Input type="datetime-local" value={toLocalInput(event.end)} onChange={(e) => changeEvent({ ...event, end: fromLocalInput(e.target.value) })} disabled={!editable} />
            </label>
          </div>
          <RecipientField label={t("agent.attendees")} value={event.attendees} onChange={(attendees) => changeEvent({ ...event, attendees })} recipients={recipients} disabled={!editable} />
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-muted-foreground">{t("agent.description")}</span>
            <Input value={event.description} onChange={(e) => changeEvent({ ...event, description: e.target.value })} disabled={!editable} />
          </label>
          <label className="flex items-center gap-2 text-xs">
            <input type="checkbox" checked={event.send_invite} onChange={(e) => changeEvent({ ...event, send_invite: e.target.checked })} disabled={!editable} />
            {t("agent.sendInvite")}
          </label>
        </div>
      )}

      {risk && (
        <div className="flex flex-col gap-2 rounded-md border border-warning-border bg-warning-subtle p-2.5 text-xs" role="alert">
          <p className="flex items-start gap-1.5 font-medium text-warning-foreground">
            <TriangleAlert className="mt-0.5 size-3.5 shrink-0" />
            {risk.flagged_sources > 0 ? t("agent.riskFlagged") : t("agent.riskUnscanned")}
          </p>
          {risk.documents.length > 0 && (
            <p className="text-muted-foreground">{t("agent.riskDocuments", { titles: risk.documents.join(", ") })}</p>
          )}
          {editable && (
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={riskAccepted} onChange={(e) => setRiskAccepted(e.target.checked)} />
              {t("agent.riskAcknowledge")}
            </label>
          )}
        </div>
      )}

      {(error || (expired && state.status !== "rejected")) && (
        <p className="flex items-start gap-1.5 rounded-md bg-destructive/10 p-2 text-xs text-destructive" role="alert">
          <TriangleAlert className="mt-0.5 size-3.5 shrink-0" />
          {expired ? t("agent.expired") : error}
        </p>
      )}

      {editable || busy ? (
        <div className="flex justify-end gap-2">
          <Button variant="outline" size="sm" onClick={onReject} disabled={busy}>
            {t("agent.cancel")}
          </Button>
          <Button size="sm" onClick={() => void approve()} disabled={busy || (isEmail && email.to.length === 0) || (risk !== null && !riskAccepted)}>
            {busy ? t("agent.sending") : isEmail ? t("agent.send") : t("agent.createEvent")}
          </Button>
        </div>
      ) : state.status === "executed" ? (
        <div className="flex flex-wrap items-center gap-2 text-sm font-medium text-success-foreground">
          {isEmail ? t("agent.sent", { time: state.time ?? "" }) : t("agent.created", { time: state.time ?? "" })}
          {state.demo && (
            <span className="w-full text-xs font-normal text-muted-foreground" data-testid="email-demo-note">
              {t("agent.demoNotSent")}
            </span>
          )}
          {!isEmail && (
            <Button size="sm" variant="outline" className="ml-auto" onClick={() => void download()}>
              <Download />
              {t("agent.downloadIcs")}
            </Button>
          )}
        </div>
      ) : state.status === "failed" ? (
        <p className="text-sm text-destructive">{t("agent.failed", { error: state.error ?? "" })}</p>
      ) : state.status === "rejected" ? (
        <p className="text-sm text-muted-foreground">{t("agent.rejected")}</p>
      ) : null}
    </section>
  );
}
