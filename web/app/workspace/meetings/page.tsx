import { Suspense } from "react";

import { MeetingsView } from "@/components/meetings/meetings-view";
import { PageSkeleton } from "@/components/shell/skeletons";

export default function MeetingsPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <MeetingsView />
    </Suspense>
  );
}
