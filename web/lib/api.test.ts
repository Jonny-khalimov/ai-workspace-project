import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { ApiError, apiFetch, errorMessage, isNetworkError, toApiError } from "@/lib/api";
import { allKorean } from "@/lib/i18n/messages/ko";
import { registerMessages } from "@/lib/i18n/store";

/**
 * When the API is stopped or slow, users must see a friendly, translated message, never the
 * browser's raw "TypeError: Failed to fetch". The real error goes to the console for developers.
 */
const NETWORK = "서버에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.";
const TIMEOUT = "서버 응답이 너무 늦습니다. 잠시 후 다시 시도해 주세요.";

beforeAll(() => registerMessages("ko", allKorean));
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("apiFetch", () => {
  it("turns 'Failed to fetch' into a translated ApiError and logs the real error", async () => {
    const log = vi.spyOn(console, "error").mockImplementation(() => undefined);
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    const err = await apiFetch("http://localhost:8000/x").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).message).toBe(NETWORK);
    expect(isNetworkError(err)).toBe(true);
    expect(log).toHaveBeenCalledWith("[api] network error:", expect.any(TypeError));
  });

  it("gives up with a timeout message when the server does not start answering", async () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    vi.useFakeTimers();
    vi.stubGlobal(
      "fetch",
      vi.fn((_url: string, init: RequestInit) => new Promise((_, reject) => init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))))),
    );
    const pending = apiFetch("http://localhost:8000/slow", {}, 1000).catch((e: unknown) => e);
    await vi.advanceTimersByTimeAsync(1000);
    const err = await pending;
    expect((err as ApiError).message).toBe(TIMEOUT);
    expect((err as ApiError).code).toBe("timeout");
  });

  it("passes the caller's own cancel (the chat's Stop button) through unchanged", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((_url: string, init: RequestInit) => new Promise((_, reject) => init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))))),
    );
    const controller = new AbortController();
    const pending = apiFetch("http://localhost:8000/chat", { signal: controller.signal }).catch((e: unknown) => e);
    controller.abort();
    const err = await pending;
    expect(err).toBeInstanceOf(DOMException);
    expect(isNetworkError(err)).toBe(false);
  });
});

describe("toApiError", () => {
  it("treats a proxy's 502/503/504 (no JSON) as 'server unreachable'", () => {
    for (const status of [502, 503, 504]) {
      const err = toApiError(status, null);
      expect(err.message).toBe(NETWORK);
      expect(isNetworkError(err)).toBe(true);
    }
  });
  it("never shows 'Request failed (HTTP 500)'", () => {
    expect(toApiError(500, null).message).toBe("서버에서 문제가 생겼습니다. 잠시 후 다시 시도해 주세요.");
  });
});

describe("errorMessage", () => {
  it("shows our own ApiError messages", () => {
    expect(errorMessage(new ApiError("팀 이름이 이미 있습니다.", 409), "fallback")).toBe("팀 이름이 이미 있습니다.");
  });
  it("hides raw browser errors and logs them instead", () => {
    const log = vi.spyOn(console, "error").mockImplementation(() => undefined);
    expect(errorMessage(new TypeError("Failed to fetch"), "fallback")).toBe(NETWORK);
    expect(errorMessage(new SyntaxError("Unexpected token < in JSON"), "fallback")).toBe("fallback");
    expect(log).toHaveBeenCalledTimes(2);
  });
});
