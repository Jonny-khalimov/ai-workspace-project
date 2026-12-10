import { Suspense } from "react";

import { InviteView } from "@/components/invite-view";

// Public page (proxy.ts only protects /workspace): /invite/<employee key>. useParams is per-request → <Suspense>.
export default function InvitePage() {
  return (
    <main className="flex flex-1 items-center justify-center p-4 sm:p-8">
      <Suspense>
        <InviteView />
      </Suspense>
    </main>
  );
}
