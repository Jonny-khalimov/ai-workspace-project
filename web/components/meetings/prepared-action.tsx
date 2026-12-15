"use client";

import { useState } from "react";

import { ApprovalCard, type ApprovalState, stateFromAction } from "@/components/chat/approval-card";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { approveAction, type CalendarPayload, type EmailPayload, getAction, rejectAction } from "@/lib/agent";
import { ApiError } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import type { PreparedAction } from "@/lib/meetings";

/**
 * The same approval card as in the chat, in a dialog: the agent's send_email / calendar tool runs
 * only after "send" is clicked, and the server checks the recipients again.
 */
export function PreparedActionDialog({ action, onClose }: { action: PreparedAction; onClose: () => void }) {
  const { t, locale } = useI18n();
  const id = action.approval.action_id;
  const [state, setState] = useState<ApprovalState>({ status: "pending" });

  async function approve(edited: EmailPayload | CalendarPayload, acknowledgeRisk: boolean) {
    setState({ status: "submitting" });
    try {
      // The answer is a stream (the agent run continues): we only wait for its end.
      await approveAction(id, edited, () => undefined, new AbortController().signal, acknowledgeRisk);
    } catch (err) {
      if (!(err instanceof ApiError && (err.status === 409 || err.status === 410))) {
        setState({ status: "pending" }); // refused, e.g. an outside address: the card shows why
        throw err;
      }
    }
    setState(stateFromAction(await getAction(id), locale));
  }

  async function reject() {
    onClose();
    await rejectAction(id, () => undefined, new AbortController().signal).catch(() => undefined); // it expires anyway
  }

  return (
    <Dialog open onOpenChange={(open) => !open && state.status !== "submitting" && (state.status === "pending" ? void reject() : onClose())}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl" data-testid="prepared-action">
        <DialogHeader>
          <DialogTitle>{t("meetings.page.approvalTitle")}</DialogTitle>
        </DialogHeader>
        {action.note && state.status === "pending" && (
          <p className="rounded-md bg-amber-500/10 p-2 text-sm text-amber-800 dark:text-amber-300">
            {t(action.note === "date_guessed" ? "meetings.page.dateGuessed" : "meetings.page.recipientsCut")}
          </p>
        )}
        <ApprovalCard approval={action.approval} state={state} onApprove={approve} onReject={() => void reject()} />
      </DialogContent>
    </Dialog>
  );
}
