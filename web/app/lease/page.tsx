import type { Metadata } from "next";

import { LeaseView } from "@/components/lease/lease-view";
import { PublicPage } from "@/components/site/public-page";

export const metadata: Metadata = {
  title: "전세·월세 계약서 위험 분석 | Lease contract checker",
  description: "로그인 없이 전세·월세 계약서의 위험 신호를 확인하세요. Check a Korean lease for warning signs.",
};

/** Public page: no login. Everything happens in the browser (see components/lease/lease-view.tsx). */
export default function LeasePage() {
  return (
    <PublicPage title="lease.title">
      <LeaseView />
    </PublicPage>
  );
}
