import { Suspense } from "react";

import { HiringGate } from "@/components/hiring/gate";
import { OpeningView } from "@/components/hiring/opening-view";
import { PageSkeleton } from "@/components/shell/skeletons";

export default function OpeningPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <HiringGate>
        <OpeningView />
      </HiringGate>
    </Suspense>
  );
}
