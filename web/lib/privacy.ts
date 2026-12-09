/**
 * Step 11 (PIPA): delete my account / the whole organization. The backend checks the
 * confirmation text again; these dialogs only make it hard to do by accident.
 */

import { api } from "@/lib/api";

/** The word the user types to confirm deleting their account. */
export const DELETE_ACCOUNT_WORD = "삭제";

export const deleteMyAccount = (confirm: string) => api<void>("/me", { method: "DELETE", json: { confirm } });

export const deleteOrganization = (confirmName: string) =>
  api<void>("/organization", { method: "DELETE", json: { confirm_name: confirmName } });
