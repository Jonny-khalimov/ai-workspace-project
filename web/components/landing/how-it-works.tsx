import { ScanSearch, ShieldCheck, Upload } from "lucide-react";

import { SectionHeading } from "@/components/landing/products";
import { T } from "@/components/site/t";
import type { MessageKey } from "@/lib/i18n";

const STEPS = [
  { key: "upload", icon: Upload },
  { key: "analyze", icon: ScanSearch },
  { key: "verify", icon: ShieldCheck },
] as const;

export function HowItWorks() {
  return (
    <section aria-labelledby="how-title" className="border-y bg-surface">
      <div className="mx-auto max-w-page px-4 py-20 sm:px-6">
        <SectionHeading id="how-title" title="landing.how.title" />
        <ol className="mt-10 grid gap-6 md:grid-cols-3">
          {STEPS.map(({ key, icon: Icon }, i) => (
            <li key={key} className="flex gap-4">
              <span className="grid size-10 shrink-0 place-items-center rounded-full bg-brand text-sm font-semibold text-brand-foreground" aria-hidden>
                {i + 1}
              </span>
              <div>
                <h3 className="flex items-center gap-2 text-lg font-semibold">
                  <Icon className="size-4 text-brand" aria-hidden />
                  <T k={`landing.how.steps.${key}.title` as MessageKey} />
                </h3>
                <p className="mt-1 text-sm text-foreground-secondary">
                  <T k={`landing.how.steps.${key}.body` as MessageKey} />
                </p>
              </div>
            </li>
          ))}
        </ol>
      </div>
    </section>
  );
}
