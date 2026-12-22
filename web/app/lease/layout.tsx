import type { ReactNode } from "react";

import { I18nProvider } from "@/lib/i18n";
import { lease } from "@/lib/i18n/messages/ko/lease";

/** /lease adds its own Korean text to the shared part from the root layout. */
export default function LeaseLayout({ children }: { children: ReactNode }) {
  return <I18nProvider messages={{ lease }}>{children}</I18nProvider>;
}
