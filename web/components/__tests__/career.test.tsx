/** Feature 5: the browser side of the career report (untrusted text, numbering, error texts). */

import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { EvidenceList } from "@/components/career/evidence";
import { QuestionsSection } from "@/components/career/questions-section";
import { toApiError } from "@/lib/api";
import { careerError } from "@/lib/career/api";
import type { Question } from "@/lib/career/types";
import { I18nProvider } from "@/lib/i18n";
import { allKorean } from "@/lib/i18n/messages/ko";
import { registerMessages } from "@/lib/i18n/store";
import type { Text } from "@/lib/public-page";

// errorMessage() translates outside React, from the shared store the providers fill in the app.
registerMessages("ko", allKorean);

const text = (value: string): Text => ({ ko: value, en: value });
const question = (group: Question["group"], value: string): Question => ({
  group,
  question: text(value),
  why: text("why"),
  good_answer: text("good"),
  outline: null,
  evidence: [],
});
const render = (node: React.ReactNode) => renderToStaticMarkup(<I18nProvider messages={allKorean}>{node}</I18nProvider>);

describe("interview questions", () => {
  it("are numbered in the order of the groups", () => {
    const html = render(<QuestionsSection view="seeker" questions={[question("gap", "last"), question("technical", "first"), question("project", "second")]} />);
    expect(html.replace(/<[^>]+>/g, "|")).toMatch(/1\. \|*first[\s\S]*2\. \|*second[\s\S]*3\. \|*last/);
  });
});

describe("text from resumes and web pages", () => {
  it("is shown as text, never as HTML", () => {
    const html = render(<EvidenceList items={[{ ref: "L3", quote: "<img src=x onerror=alert(1)>", page: 2 }]} />);
    expect(html).not.toContain("<img");
    expect(html).toContain("&lt;img");
    expect(html).toContain("이력서 3행");
  });
});

describe("errors", () => {
  it("explains daily limits and known codes", () => {
    const limit = toApiError(429, { detail: { message: "x", code: "rate_limited", retry_after: 4000, limit: "career_ip_day" } });
    expect(careerError(limit)).toContain("내일");
    expect(careerError(toApiError(422, { detail: { message: "x", code: "not_a_posting" } }))).toContain("채용공고");
    expect(careerError(new TypeError("fetch failed"))).toContain("연결");
  });
});
