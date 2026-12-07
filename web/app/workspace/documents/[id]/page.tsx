import { Suspense } from "react";

import { DocumentDetail } from "@/components/documents/document-detail";
import { PageSkeleton } from "@/components/shell/skeletons";

// useParams/useSearchParams are per-request, so the client component sits inside <Suspense>.
export default function DocumentPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <DocumentDetail />
    </Suspense>
  );
}
