import { Suspense } from "react";

import { NewMeeting } from "@/components/meetings/new-meeting";
import { PageSkeleton } from "@/components/shell/skeletons";

// The only page with microphone permission: see RECORDER_PAGE in next.config.ts.
export default function NewMeetingPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <NewMeeting />
    </Suspense>
  );
}
