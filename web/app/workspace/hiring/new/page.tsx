import { Suspense } from "react";

import { HiringGate } from "@/components/hiring/gate";
import { NewOpening } from "@/components/hiring/new-opening";
import { PageSkeleton } from "@/components/shell/skeletons";

export default function NewOpeningPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <HiringGate>
        <NewOpening />
      </HiringGate>
    </Suspense>
  );
}
