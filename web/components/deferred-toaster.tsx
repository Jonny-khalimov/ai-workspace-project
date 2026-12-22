"use client";

import dynamic from "next/dynamic";

/**
 * The toast container is not needed for the first paint: toasts only appear after the user does
 * something. Loading it after hydration keeps sonner (~35 KB) out of the first JavaScript on pages
 * that never show a toast (/, /login). Pages that call toast() still bundle sonner themselves.
 */
const Toaster = dynamic(() => import("@/components/ui/sonner").then((m) => m.Toaster), { ssr: false });

export function DeferredToaster() {
  return <Toaster position="bottom-right" richColors closeButton />;
}
