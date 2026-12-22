import type { Metadata } from "next";

import { CareerView } from "@/components/career/career-view";
import { PublicPage } from "@/components/site/public-page";

export const metadata: Metadata = {
  title: "이력서·채용공고 분석 | Career assistant",
  description: "로그인 없이 이력서와 채용공고를 비교하고 면접을 준비하세요. Compare your resume with a job posting and prepare for the interview.",
};

/** Public page: no login. Nothing is stored (see components/career/career-view.tsx). */
export default function CareerPage() {
  return (
    <PublicPage title="career.title">
      <CareerView />
    </PublicPage>
  );
}
