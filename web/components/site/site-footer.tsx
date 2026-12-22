import Link from "next/link";

import { LogoMark } from "@/components/site/logo";
import { T } from "@/components/site/t";

export const GITHUB_URL = "https://github.com/amirshokhkhalimov-cmd/ai-workspace-project";

/** Footer of the public pages. A server component: only the <T> texts hydrate. */
export function SiteFooter() {
  const link = "rounded-sm text-muted-foreground transition-colors hover:text-foreground";
  return (
    <footer className="border-t bg-surface">
      <div className="mx-auto grid max-w-page gap-8 px-4 py-10 sm:grid-cols-[2fr_1fr_1fr] sm:px-6">
        <div className="flex flex-col gap-3">
          <Link href="/" className="flex w-fit items-center gap-2 rounded-md font-semibold tracking-tight">
            <LogoMark /> AI Workspace
          </Link>
          <p className="max-w-sm text-sm text-muted-foreground">
            <T k="site.footer.tagline" />
          </p>
        </div>
        <nav aria-labelledby="footer-products" className="flex flex-col gap-2 text-sm">
          <h2 id="footer-products" className="font-semibold">
            <T k="site.footer.products" />
          </h2>
          <Link href="/career" className={link}>
            <T k="site.career.title" />
          </Link>
          <Link href="/lease" className={link}>
            <T k="site.lease.title" />
          </Link>
          <Link href="/login" className={link}>
            <T k="site.workspace.title" />
          </Link>
        </nav>
        <nav aria-labelledby="footer-project" className="flex flex-col gap-2 text-sm">
          <h2 id="footer-project" className="font-semibold">
            <T k="site.footer.project" />
          </h2>
          <a href={GITHUB_URL} className={link} target="_blank" rel="noopener noreferrer">
            <T k="site.footer.github" />
          </a>
          <Link href="/privacy" className={link}>
            <T k="site.footer.privacy" />
          </Link>
        </nav>
      </div>
      <p className="border-t px-4 py-4 text-center text-xs text-muted-foreground">© 2026 AI Workspace · Amirshokh Khalimov</p>
    </footer>
  );
}
