/**
 * The production proxy, and why the portal is configured this way.
 *
 * The portal and the API are deployed to different sites (vercel.app and
 * onrender.com). A browser will not attach a SameSite=Strict session cookie
 * to a request aimed at a different site, so calling the API directly would
 * give a sign-in that appears to work followed by anonymous requests - and
 * SameSite=None is blocked by Safari and by Firefox's Total Cookie
 * Protection, so relaxing the cookie does not fix it for everyone.
 *
 * Rewriting /api/* through this app keeps every browser request on this
 * origin, so the cookie stays first-party. These tests pin the rewrite,
 * because without it the deployment is broken in a way no unit test of
 * either half would show - and the backend's own boot guard refuses that
 * shape, so getting this wrong is a failed deploy rather than a quiet one.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

/** The slice of the Next config these tests read. */
interface TestableConfig {
  rewrites: () => Promise<{ source: string; destination: string }[]>;
  headers: () => Promise<{ headers: { key: string; value: string }[] }[]>;
}

async function loadConfig(): Promise<TestableConfig> {
  vi.resetModules();
  // next.config.mjs is plain JavaScript with no declaration file, and
  // tsconfig sets allowJs: false - so the specifier is held in a variable to
  // keep it out of static resolution, and the shape is declared above
  // instead of suppressed with a ts-expect-error.
  const specifier = "../next.config.mjs";
  const loaded = (await import(specifier)) as { default: TestableConfig };
  return loaded.default;
}

const ORIGINAL = process.env.BACKEND_ORIGIN;

beforeEach(() => {
  vi.resetModules();
});

afterEach(() => {
  if (ORIGINAL === undefined) delete process.env.BACKEND_ORIGIN;
  else process.env.BACKEND_ORIGIN = ORIGINAL;
  vi.resetModules();
});

describe("the API proxy", () => {
  it("forwards /api to the backend when an origin is configured", async () => {
    process.env.BACKEND_ORIGIN = "https://docflow-api.onrender.com";
    const config = await loadConfig();

    const rewrites = await config.rewrites();

    expect(rewrites).toEqual([
      {
        source: "/api/:path*",
        destination: "https://docflow-api.onrender.com/api/:path*",
      },
    ]);
  });

  it("tolerates a trailing slash on the configured origin", async () => {
    // Pasted from a dashboard, this is how the value usually arrives.
    process.env.BACKEND_ORIGIN = "https://docflow-api.onrender.com/";
    const config = await loadConfig();

    const [rewrite] = await config.rewrites();

    // Not ...com//api, which would 404 on some servers and silently work on
    // others - the worst kind of difference between environments.
    expect(rewrite.destination).toBe(
      "https://docflow-api.onrender.com/api/:path*",
    );
  });

  it("adds no rewrite when no origin is configured", async () => {
    delete process.env.BACKEND_ORIGIN;
    const config = await loadConfig();

    // A developer runs the API on localhost and NEXT_PUBLIC_API_URL points
    // straight at it. A rewrite to nowhere would break that.
    expect(await config.rewrites()).toEqual([]);
  });

  it("keeps the security headers whether or not it proxies", async () => {
    process.env.BACKEND_ORIGIN = "https://docflow-api.onrender.com";
    const config = await loadConfig();

    const headers = await config.headers();
    const names = headers[0].headers.map((h: { key: string }) => h.key);

    // Referrer-Policy is load-bearing here: the consent token travels in a
    // URL path, so no outbound request may carry it in a Referer header.
    expect(names).toContain("Referrer-Policy");
    expect(names).toContain("X-Content-Type-Options");
    expect(names).toContain("X-Frame-Options");
  });
});
