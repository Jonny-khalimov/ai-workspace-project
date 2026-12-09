import { fileURLToPath } from "node:url";

import { defineConfig } from "vitest/config";

// Step 11: component tests (XSS). Components are rendered to an HTML string on Node,
// so no browser or DOM library is needed.
export default defineConfig({
  resolve: { alias: { "@": fileURLToPath(new URL(".", import.meta.url)) } },
  oxc: { jsx: { runtime: "automatic" } },
  test: { environment: "node", include: ["**/*.test.{ts,tsx}"], exclude: ["node_modules/**", ".next/**"] },
});
