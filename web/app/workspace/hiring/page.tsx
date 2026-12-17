import { Suspense } from "react";

import { HiringGate } from "@/components/hiring/gate";
import { HiringView } from "@/components/hiring/hiring-view";
import { PageSkeleton } from "@/components/shell/skeletons";

export default function HiringPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <HiringGate>
        <HiringView />
      </HiringGate>
    </Suspense>
  );
}
