import { EyeOff, Landmark, Trash2 } from "lucide-react";
import Link from "next/link";

import { SectionHeading } from "@/components/landing/products";
import { T } from "@/components/site/t";
import type { MessageKey } from "@/lib/i18n";

const ITEMS = [
  { key: "anonymous", icon: Trash2 },
  { key: "pipa", icon: Landmark },
  { key: "blind", icon: EyeOff },
] as const;

export function Trust() {
  return (
    <section aria-labelledby="trust-title" className="mx-auto max-w-page px-4 py-20 sm:px-6">
      <SectionHeading id="trust-title" title="landing.trust.title" />
      <ul className="mt-10 grid gap-4 md:grid-cols-3">
        {ITEMS.map(({ key, icon: Icon }) => (
          <li key={key} className="rounded-2xl border bg-surface p-6 shadow-xs">
            <Icon className="size-5 text-success" aria-hidden />
            <h3 className="mt-4 text-lg font-semibold">
              <T k={`landing.trust.${key}.title` as MessageKey} />
            </h3>
            <p className="mt-2 text-sm text-foreground-secondary">
              <T k={`landing.trust.${key}.body` as MessageKey} />
            </p>
          </li>
        ))}
      </ul>
      <p className="mt-6 text-sm">
        <Link href="/privacy" className="rounded-sm text-brand underline underline-offset-4">
          <T k="site.footer.privacy" />
        </Link>
      </p>
    </section>
  );
}
