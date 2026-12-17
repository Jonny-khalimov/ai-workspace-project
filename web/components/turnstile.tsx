"use client";

import { useEffect, useRef, useState } from "react";

import { useI18n } from "@/lib/i18n";

/**
 * Cloudflare Turnstile: gives the browser a one-time token that the API checks with Cloudflare
 * (api/core/security/turnstile.py). The widget alone protects nothing.
 *
 * Without a site key (CI, E2E) it hands out a fixed test token, which only an API in fake mode
 * accepts: the real API refuses it.
 */
const SITE_KEY = process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY ?? "";
const SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
const TEST_TOKEN = "fake-turnstile-ok";

type Options = {
  sitekey: string;
  action: string;
  language: string;
  size: "flexible";
  callback: (token: string) => void;
  "expired-callback": () => void;
  "error-callback": () => void;
};
type TurnstileApi = { render: (el: HTMLElement, options: Options) => string; remove: (id: string) => void };
declare global {
  interface Window {
    turnstile?: TurnstileApi;
  }
}

let loading: Promise<TurnstileApi> | null = null;

function loadTurnstile(): Promise<TurnstileApi> {
  loading ??= new Promise<TurnstileApi>((resolve, reject) => {
    const script = document.createElement("script");
    script.src = SCRIPT;
    script.async = true;
    script.onload = () => (window.turnstile ? resolve(window.turnstile) : reject(new Error("turnstile")));
    script.onerror = () => {
      script.remove();
      loading = null; // the next visit of this step tries again
      reject(new Error("turnstile"));
    };
    document.head.append(script);
  });
  return loading;
}

/**
 * A token works once: change the `key` of this component to get a new one after each request.
 * `action` names the page: the API refuses a token that was made for another page.
 */
export function Turnstile({ action = "lease", onToken }: { action?: "lease" | "career"; onToken: (token: string | null) => void }) {
  const { t, locale } = useI18n();
  const container = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!SITE_KEY) {
      onToken(TEST_TOKEN);
      return;
    }
    let widget: string | null = null;
    let alive = true;
    loadTurnstile().then(
      (turnstile) => {
        if (!alive || !container.current) return;
        widget = turnstile.render(container.current, {
          sitekey: SITE_KEY,
          action,
          language: locale,
          size: "flexible",
          callback: (token) => {
            setFailed(false);
            onToken(token);
          },
          "expired-callback": () => onToken(null),
          "error-callback": () => {
            setFailed(true); // for example 110200: this hostname is not allowed for the site key
            onToken(null);
          },
        });
      },
      () => alive && setFailed(true),
    );
    return () => {
      alive = false;
      onToken(null);
      if (widget) window.turnstile?.remove(widget);
    };
  }, [action, locale, onToken]);

  if (!SITE_KEY) return <p className="text-xs text-muted-foreground">{t("lease.turnstile.test")}</p>;
  return (
    <div>
      <div ref={container} className="min-h-16 w-full" data-testid="lease-turnstile" />
      {failed && <p className="text-sm text-destructive">{t("lease.turnstile.failed")}</p>}
    </div>
  );
}
