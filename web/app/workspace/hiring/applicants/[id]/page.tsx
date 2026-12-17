import { Suspense } from "react";

import { HiringGate } from "@/components/hiring/gate";
import { ApplicantView } from "@/components/hiring/applicant-view";
import { PageSkeleton } from "@/components/shell/skeletons";

export default function ApplicantPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <HiringGate>
        <ApplicantView />
      </HiringGate>
    </Suspense>
  );
}
