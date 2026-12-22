import type { ReactNode } from "react";

import { I18nProvider } from "@/lib/i18n";
import { career } from "@/lib/i18n/messages/ko/career";
import { lease } from "@/lib/i18n/messages/ko/lease";

/** /career uses its own text plus a few shared public-page strings that live in "lease". */
export default function CareerLayout({ children }: { children: ReactNode }) {
  return <I18nProvider messages={{ career, lease }}>{children}</I18nProvider>;
}
