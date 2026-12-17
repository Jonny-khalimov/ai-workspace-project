import type { Locale } from "@/lib/i18n";

/** 280000000 -> "2억 8,000만 원" / "KRW 280,000,000" (like api/apps/lease/money.py). */
export function formatWon(amount: number, locale: Locale): string {
  if (locale === "en") return `KRW ${amount.toLocaleString("en-US")}`;
  if (amount === 0 || amount % 10_000) return `${amount.toLocaleString("ko-KR")}원`;
  const man = amount / 10_000;
  const [eok, rest] = [Math.floor(man / 10_000), man % 10_000];
  return `${[eok ? `${eok.toLocaleString("ko-KR")}억` : "", rest ? `${rest.toLocaleString("ko-KR")}만` : ""].filter(Boolean).join(" ")} 원`;
}

/** "280,000,000" or "" -> a number or null. Letters are ignored. */
export function parseAmount(text: string): number | null {
  const digits = text.replace(/\D/g, "");
  return digits ? Math.min(Number(digits), 1_000_000_000_000) : null;
}
