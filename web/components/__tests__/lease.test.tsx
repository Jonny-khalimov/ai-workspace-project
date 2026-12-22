/** Feature 4: the browser side of the lease checker (redaction geometry, amounts, untrusted text). */

import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { ReportView } from "@/components/lease/report-view";
import { toApiError } from "@/lib/api";
import { I18nProvider } from "@/lib/i18n";
import { allKorean } from "@/lib/i18n/messages/ko";
import { registerMessages } from "@/lib/i18n/store";
import { leaseError } from "@/lib/lease/api";
import { formatWon, parseAmount } from "@/lib/lease/format";
import { boxFrom, boxPixels, detectType, fitSize } from "@/lib/lease/pages";
import type { Report, Text } from "@/lib/lease/types";

// errorMessage() translates outside React, from the shared store the providers fill in the app.
registerMessages("ko", allKorean);

describe("redaction", () => {
  it("accepts a drag in any direction and keeps the box on the page", () => {
    const box = boxFrom({ x: 0.75, y: 0.5 }, { x: 0.25, y: 0.25 });
    expect(box).toEqual({ x: 0.25, y: 0.25, width: 0.5, height: 0.25 });
    expect(boxFrom({ x: 0.5, y: 0.5 }, { x: 3, y: -2 })).toEqual({ x: 0.5, y: 0, width: 0.5, height: 0.5 });
  });

  it("ignores a tap", () => {
    expect(boxFrom({ x: 0.5, y: 0.5 }, { x: 0.501, y: 0.5 })).toBeNull();
  });

  it("rounds outwards: no readable pixel stays at the edge", () => {
    const p = boxPixels({ x: 0.1234, y: 0.2, width: 0.3001, height: 0.1 }, 999, 1413);
    expect(p.x).toBeLessThanOrEqual(0.1234 * 999);
    expect(p.x + p.width).toBeGreaterThanOrEqual((0.1234 + 0.3001) * 999);
    expect(p.y + p.height).toBeGreaterThanOrEqual(0.3 * 1413);
    expect(Object.values(p).every(Number.isInteger)).toBe(true);
  });

  it("only makes pictures smaller", () => {
    expect(fitSize(4000, 3000)).toEqual({ width: 2000, height: 1500 });
    expect(fitSize(600, 800)).toEqual({ width: 600, height: 800 });
  });
});

describe("file types come from the bytes", () => {
  it.each([
    [[0xff, 0xd8, 0xff, 0xe0], "jpeg"],
    [[0x89, 0x50, 0x4e, 0x47], "png"],
    [[0x25, 0x50, 0x44, 0x46, 0x2d], "pdf"],
    [[0x4d, 0x5a], null],
    [[], null],
  ])("%j -> %s", (bytes, type) => {
    expect(detectType(new Uint8Array(bytes))).toBe(type);
  });
});

describe("amounts", () => {
  it.each([
    [280_000_000, "2억 8,000만 원"],
    [100_000_000, "1억 원"],
    [700_000, "70만 원"],
    [1_234_567, "1,234,567원"],
    [0, "0원"],
  ])("%d -> %s", (won, text) => {
    expect(formatWon(won, "ko")).toBe(text);
  });

  it("reads typed amounts", () => {
    expect(parseAmount("280,000,000")).toBe(280_000_000);
    expect(parseAmount("")).toBeNull();
    expect(parseAmount("abc")).toBeNull();
  });
});

describe("messages", () => {
  const limited = (limit: string) => leaseError(toApiError(429, { detail: { message: "x", code: "rate_limited", retry_after: 50_000, limit } }));

  it("says which daily limit was reached", () => {
    expect(limited("lease_ip_day")).toContain("내일");
    expect(limited("lease_ip_day")).not.toBe(limited("lease_total_day"));
  });

  it("falls back to the waiting time for short limits", () => {
    expect(limited("lease_attempt_minute")).toContain("분");
  });
});

describe("the report shows untrusted text as plain text", () => {
  const ATTACK = '<img src=x onerror="alert(1)"><script>alert(1)</script>';
  const text: Text = { ko: ATTACK, en: ATTACK };
  const report = {
    id: "r", created_at: "2026-12-16T00:00:00Z", overall: "high", summary: text, by_ai: true, disclaimer: text,
    checks: [{
      id: "owner", group: "registry", status: "high", title: text, finding: text, why: text, action: text, sources: ["law"], explanation: text,
      evidence: [{ label: text, value: text, source: "contract", page: 1 }],
    }],
    valuation: {
      status: "ok", basis: "nearby", estimated_value: 100_000_000, deals_used: 1, months: 12, incomplete: false, resolved_address: null,
      comparables: [{ name: ATTACK, dong: ATTACK, jibun: null, area_m2: 59, floor: "2", built: null, deal_date: "2026-10-01", price: 100_000_000, direct: true }],
    },
    contract: {}, contract_meta: {}, registry: null, registry_meta: {},
    sources: [{ id: "law", title: text, url: "https://www.law.go.kr/" }], sources_reviewed_on: "2026-12-16",
    next_steps: [{ text, sources: [] }], injection_flagged: false,
  } as unknown as Report;

  it("escapes every field", () => {
    const html = renderToStaticMarkup(
      <I18nProvider messages={allKorean}>
        <ReportView signed={{ report, signature: "s" }} redacted={[]}>
          {null}
        </ReportView>
      </I18nProvider>,
    );
    expect(html).toContain("&lt;script&gt;");
    expect(html).not.toMatch(/<script|<img/i);
  });
});
