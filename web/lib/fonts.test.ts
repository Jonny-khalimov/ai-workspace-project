import { describe, expect, it } from "vitest";

import { coversText, parseUnicodeRange } from "@/lib/fonts";

const codes = (text: string) => new Set([...text].map((c) => c.codePointAt(0)!));

describe("Pretendard subset matching", () => {
  it("parses single code points, ranges and wildcards", () => {
    expect(parseUnicodeRange("U+ac00-ad0b, U+ff07, U+4??")).toEqual([
      [0xac00, 0xad0b],
      [0xff07, 0xff07],
      [0x400, 0x4ff],
    ]);
  });

  it("finds the subsets a page's text needs", () => {
    expect(coversText("U+ac00-ad0b", codes("가나다"))).toBe(true); // 가 = U+AC00
    expect(coversText("U+ac00-ad0b", codes("hello"))).toBe(false);
  });
});
