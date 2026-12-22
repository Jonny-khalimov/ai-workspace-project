import type { ReactNode } from "react";

import { PublicHeader } from "@/components/site/public-header";
import { SiteFooter } from "@/components/site/site-footer";
import { T } from "@/components/site/t";
import type { MessageKey } from "@/lib/i18n";

/**
 * Frame of /career and /lease: header, a server-rendered <h1>, the interactive tool, footer.
 * The title is in the first HTML, outside the big client component, so it paints before any
 * JavaScript runs (good for LCP and for search engines).
 */
export function PublicPage({ title, children }: { title: MessageKey; children: ReactNode }) {
  return (
    <>
      <PublicHeader />
      <main id="main" className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-3 px-4 pt-8 pb-16 sm:px-8">
        <h1 className="text-2xl font-bold sm:text-3xl">
          <T k={title} />
        </h1>
        {children}
      </main>
      <SiteFooter />
    </>
  );
}
