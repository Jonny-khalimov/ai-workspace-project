/** The screen shown after sign-up while the account waits for its email confirmation. */

import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { SignupCheckEmail } from "@/components/signup-check-email";
import { I18nProvider } from "@/lib/i18n";
import { allKorean } from "@/lib/i18n/messages/ko";

const render = (email: string) =>
  renderToStaticMarkup(
    <I18nProvider messages={allKorean}>
      <SignupCheckEmail email={email} />
    </I18nProvider>,
  );

describe("SignupCheckEmail", () => {
  it("shows the address and a link to the login page", () => {
    const html = render("kim@example.com");
    expect(html).toContain("kim@example.com");
    expect(html).toContain('href="/login"');
  });

  it("has nothing to submit again (each submit sends another email)", () => {
    const html = render("kim@example.com");
    expect(html).not.toMatch(/<(form|button|input)[\s>]/i);
  });

  it("shows the address as plain text", () => {
    expect(render("<img src=x onerror=alert(1)>@example.com")).not.toMatch(/<img/i);
  });
});
