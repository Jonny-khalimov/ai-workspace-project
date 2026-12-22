import { ArrowRight, FileSearch, FileSignature } from "lucide-react";
import Link from "next/link";

import { T } from "@/components/site/t";
import type { MessageKey } from "@/lib/i18n";

const CTAS: { href: string; title: MessageKey; body: MessageKey; icon: typeof FileSearch; testId: string }[] = [
  { href: "/career", title: "landing.hero.career.title", body: "landing.hero.career.body", icon: FileSearch, testId: "cta-career" },
  { href: "/lease", title: "landing.hero.lease.title", body: "landing.hero.lease.body", icon: FileSignature, testId: "cta-lease" },
];

/**
 * Follows the theme: a light hero with a soft blue glow in light mode, a deep navy one in dark mode
 * (hero-* tokens in globals.css). The glow is CSS gradients (.hero-glow in globals.css): no image to
 * download, so the headline (the LCP element) paints with the first HTML and CSS.
 * The headline is never animated: an element that starts invisible delays LCP.
 */
export function Hero() {
  return (
    <section className="hero-glow relative overflow-hidden text-hero-foreground">
      <div className="mx-auto flex max-w-page flex-col items-center px-4 pt-16 pb-20 text-center sm:px-6 sm:pt-24 sm:pb-28">
        <p className="rounded-full border border-hero-border bg-hero-surface/70 px-3 py-1 text-xs font-medium text-hero-muted">
          <T k="landing.hero.eyebrow" />
        </p>
        <h1 className="mt-6 max-w-3xl text-4xl font-bold tracking-tighter sm:text-5xl lg:text-6xl">
          <T k="landing.hero.title" />
        </h1>
        <p className="mt-5 max-w-2xl text-base text-hero-muted sm:text-lg">
          <T k="landing.hero.subtitle" />
        </p>

        <ul className="mt-10 grid w-full max-w-3xl gap-4 text-left sm:grid-cols-2">
          {CTAS.map(({ href, title, body, icon: Icon, testId }) => (
            <li key={href}>
              <Link
                href={href}
                className="group flex h-full flex-col gap-3 rounded-2xl border border-hero-border bg-hero-surface/80 p-6 transition-colors hover:border-hero-accent focus-visible:ring-2 focus-visible:ring-hero-accent focus-visible:outline-none motion-safe:transition-transform motion-safe:hover:-translate-y-0.5"
                data-testid={testId}
              >
                <span className="flex items-center justify-between">
                  <span className="grid size-10 place-items-center rounded-xl bg-hero-border text-hero-accent">
                    <Icon className="size-5" aria-hidden />
                  </span>
                  <span className="rounded-full border border-hero-border px-2.5 py-0.5 text-xs font-medium text-hero-accent">
                    <T k="landing.hero.noLogin" />
                  </span>
                </span>
                <span className="text-xl font-semibold tracking-tight">
                  <T k={title} />
                </span>
                <span className="text-sm text-hero-muted">
                  <T k={body} />
                </span>
                <ArrowRight className="mt-auto size-4 text-hero-accent motion-safe:transition-transform motion-safe:group-hover:translate-x-1" aria-hidden />
              </Link>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
