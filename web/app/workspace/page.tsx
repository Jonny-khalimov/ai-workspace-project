import { redirect } from "next/navigation";

/**
 * /workspace has no page of its own: chat is the main tool, so we go straight there.
 * (A dashboard would repeat what the sidebar already shows: one click less is better.)
 */
export default function WorkspacePage() {
  redirect("/workspace/chat");
}
