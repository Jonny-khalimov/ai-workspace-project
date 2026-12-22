import { cn } from "@/lib/utils";

/** Our own mark: a brand-blue tile with two offset bars (a document and its answer). */
export function LogoMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 28 28" className={cn("size-7 shrink-0", className)} aria-hidden>
      <rect width="28" height="28" rx="8" className="fill-brand" />
      <rect x="7" y="8" width="11" height="3" rx="1.5" className="fill-brand-foreground" />
      <rect x="10" y="13" width="11" height="3" rx="1.5" className="fill-brand-foreground" opacity="0.75" />
      <rect x="7" y="18" width="7" height="3" rx="1.5" className="fill-brand-foreground" opacity="0.5" />
    </svg>
  );
}
