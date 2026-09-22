import { defineConfig } from "vitest/config";
import { fileURLToPath } from "node:url";

export default defineConfig({
  test: {
    // These tests exercise the API client and pure helpers, not components,
    // so there is no DOM to simulate. Node 24 provides fetch, FormData and
    // File natively, which is everything portal.ts touches.
    environment: "node",
    include: ["tests/**/*.test.ts"],
  },
  resolve: {
    alias: {
      // Mirror the "@/*" path mapping in tsconfig.json, so a test imports a
      // module by the same specifier the application uses. Two different
      // spellings of the same module is how a test ends up passing against
      // something the app does not actually load.
      "@": fileURLToPath(new URL("./", import.meta.url)),
    },
  },
});
