"use client";

import { type MessageKey, type Params, useI18n } from "@/lib/i18n";

/**
 * One translated string, for use inside SERVER components (they cannot call useI18n()).
 * The page layout and HTML stay server-rendered; only this tiny piece hydrates, so the text
 * switches to English without re-rendering the whole page.
 */
export function T({ k, params }: { k: MessageKey; params?: Params }) {
  const { t } = useI18n();
  return <>{t(k, params)}</>;
}
