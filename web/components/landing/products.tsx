import { FileText, FileSignature, Mic, UserSearch, UsersRound } from "lucide-react";

import { ProductPreview } from "@/components/landing/previews";
import { T } from "@/components/site/t";
import type { MessageKey } from "@/lib/i18n";
import { cn } from "@/lib/utils";

type Product = {
  key: "documents" | "meetings" | "lease" | "career" | "hiring";
  icon: typeof FileText;
  access: "public" | "team";
  span: string; // grid placement in the bento layout (md and up)
};

const PRODUCTS: Product[] = [
  { key: "documents", icon: FileText, access: "team", span: "md:col-span-4 md:row-span-2" },
  { key: "meetings", icon: Mic, access: "team", span: "md:col-span-2" },
  { key: "lease", icon: FileSignature, access: "public", span: "md:col-span-2" },
  { key: "career", icon: UserSearch, access: "public", span: "md:col-span-3" },
  { key: "hiring", icon: UsersRound, access: "team", span: "md:col-span-3" },
];

/** Bento grid of the five products, each with a small live-looking preview (fake demo data). */
export function Products() {
  return (
    <section aria-labelledby="products-title" className="mx-auto max-w-page px-4 py-20 sm:px-6">
      <SectionHeading id="products-title" title="landing.products.title" subtitle="landing.products.subtitle" />
      <ul className="mt-10 grid gap-4 md:grid-cols-6">
        {PRODUCTS.map(({ key, icon: Icon, access, span }) => (
          <li key={key} className={cn("flex flex-col gap-4 rounded-2xl border bg-surface p-5 shadow-xs", span)} data-testid={`product-${key}`}>
            <div className="flex items-start justify-between gap-3">
              <span className="grid size-9 place-items-center rounded-lg bg-brand-subtle text-brand-subtle-foreground">
                <Icon className="size-4.5" aria-hidden />
              </span>
              <span
                className={cn(
                  "rounded-full border px-2 py-0.5 text-xs font-medium",
                  access === "public" ? "border-success-border bg-success-subtle text-success-foreground" : "border-border text-muted-foreground",
                )}
              >
                <T k={access === "public" ? "landing.products.public" : "landing.products.team"} />
              </span>
            </div>
            <div>
              <h3 className="text-lg font-semibold">
                <T k={`landing.products.${key}.name` as MessageKey} />
              </h3>
              <p className="mt-1 text-sm text-foreground-secondary">
                <T k={`landing.products.${key}.body` as MessageKey} />
              </p>
            </div>
            <ProductPreview product={key} className={key === "documents" ? "flex flex-1 flex-col" : undefined} />
          </li>
        ))}
      </ul>
    </section>
  );
}

export function SectionHeading({ id, title, subtitle }: { id: string; title: MessageKey; subtitle?: MessageKey }) {
  return (
    <div className="max-w-2xl">
      <h2 id={id} className="text-3xl font-bold sm:text-4xl">
        <T k={title} />
      </h2>
      {subtitle && (
        <p className="mt-3 text-foreground-secondary">
          <T k={subtitle} />
        </p>
      )}
    </div>
  );
}
