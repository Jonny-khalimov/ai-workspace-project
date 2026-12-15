import { Suspense } from "react";

import { MeetingDetailView } from "@/components/meetings/meeting-detail";
import { PageSkeleton } from "@/components/shell/skeletons";

// useParams/useSearchParams are per-request, so the client component sits inside <Suspense>.
export default function MeetingPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <MeetingDetailView />
    </Suspense>
  );
}
