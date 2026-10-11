import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";

export default defineConfig({
  plugins: [react()],
  test: {
    // NODE IS THE DEFAULT, DELIBERATELY
    //
    // The client and helper tests exercise portal.ts and pure functions, not
    // components. Node 24 provides fetch, FormData, File and Response
    // natively, which is everything portal.ts touches - and those tests assert
    // on what is handed to fetch, so a DOM implementation's own fetch and
    // Response would be a different thing under test.
    //
    // Component tests opt in per file with
    //
    //     // @vitest-environment jsdom
    //
    // at the top. Per file rather than globally, so adding a component test
    // cannot quietly change the environment the existing ones run in.
    environment: "node",
    // .tsx as well as .ts: the first version of this matched only .ts, which
    // would have collected no component test at all and reported success.
    include: ["tests/**/*.test.ts", "tests/**/*.test.tsx"],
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
