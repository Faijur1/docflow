/**
 * Every request must go to /api/v1.
 *
 * WHY THIS FILE EXISTS
 * --------------------
 * uploadDocument and collectDocument shipped with their URLs missing the
 * /api/v1 prefix. NEXT_PUBLIC_API_URL carries no path, and every call that
 * goes through call() writes the prefix into its own path string - so the two
 * transports that do not use call() built `${API_BASE}/transfers/...`, the
 * browser requested a path matching no route, and the portal displayed
 * Starlette's bare "Not Found" against an endpoint that worked perfectly.
 *
 * tsc passed. The production build passed. A wrong URL is a string, and no
 * type checker has an opinion about the contents of a string.
 *
 * So these assert on the URL actually handed to fetch, which is the only
 * place the mistake was ever visible.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const API_BASE = "http://api.test.local";

/** Records what fetch was called with, and answers plausibly. */
function captureFetch(response?: Partial<{ status: number; body: unknown }>) {
  const calls: { url: string; init: RequestInit }[] = [];

  const fake = vi.fn(async (url: string | URL, init: RequestInit = {}) => {
    calls.push({ url: String(url), init });
    return new Response(JSON.stringify(response?.body ?? {}), {
      status: response?.status ?? 200,
      headers: { "Content-Type": "application/json" },
    });
  });

  vi.stubGlobal("fetch", fake);
  return calls;
}

/**
 * portal.ts reads NEXT_PUBLIC_API_URL once, at module load, so the env has to
 * be set before the import and the module registry reset between tests.
 */
async function loadPortal() {
  vi.stubEnv("NEXT_PUBLIC_API_URL", API_BASE);
  vi.resetModules();
  return import("@/lib/portal");
}

beforeEach(() => {
  vi.resetModules();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("every endpoint is under /api/v1", () => {
  it("uploadDocument posts to the prefixed path", async () => {
    const calls = captureFetch({ body: { status: "delivered" } });
    const { uploadDocument } = await loadPortal();

    await uploadDocument(
      "11111111-1111-1111-1111-111111111111",
      "salary_slip",
      new File([new Uint8Array([1, 2, 3])], "x.pdf", {
        type: "application/pdf",
      }),
    );

    expect(calls[0].url).toBe(
      `${API_BASE}/api/v1/transfers/11111111-1111-1111-1111-111111111111` +
        `/documents/salary_slip`,
    );
  });

  it("collectDocument gets the prefixed path", async () => {
    const calls = captureFetch();
    const { collectDocument } = await loadPortal();

    await collectDocument("22222222-2222-2222-2222-222222222222", "form_16");

    expect(calls[0].url).toBe(
      `${API_BASE}/api/v1/transfers/22222222-2222-2222-2222-222222222222` +
        `/documents/form_16`,
    );
  });

  it("the manifest endpoints are prefixed", async () => {
    const calls = captureFetch({ body: { id: "b", rejected: [] } });
    const portal = await loadPortal();

    await portal.uploadManifest(
      new File([new Uint8Array([1])], "m.csv", { type: "text/csv" }),
    );
    await portal.getBatch("44444444-4444-4444-4444-444444444444");
    await portal.requestBatchConsents("44444444-4444-4444-4444-444444444444");

    expect(calls.map((call) => call.url)).toEqual([
      `${API_BASE}/api/v1/transfers/batches`,
      `${API_BASE}/api/v1/transfers/batches/44444444-4444-4444-4444-444444444444`,
      `${API_BASE}/api/v1/transfers/batches/44444444-4444-4444-4444-444444444444/consent-requests`,
    ]);
  });

  it("a manifest upload sets no Content-Type either", async () => {
    const calls = captureFetch({ body: {} });
    const { uploadManifest } = await loadPortal();

    await uploadManifest(
      new File([new Uint8Array([1])], "m.csv", { type: "text/csv" }),
    );

    const headers = calls[0].init.headers as Record<string, string>;
    expect(Object.keys(headers).map((k) => k.toLowerCase())).not.toContain(
      "content-type",
    );
    expect(calls[0].init.credentials).toBe("include");
  });

  it("the invitation endpoints are prefixed", async () => {
    const calls = captureFetch({ body: { email: "a@b.co", awaiting_code: false } });
    const portal = await loadPortal();
    const token = "t".repeat(43);

    await portal.describeInvite(token);
    await portal.setInvitePassword(token, "A-Password-Long-Enough-42");
    await portal.confirmInvite(token, "123456");

    expect(calls.map((c) => c.url)).toEqual([
      `${API_BASE}/api/v1/auth/invites/${token}`,
      `${API_BASE}/api/v1/auth/invites/${token}/password`,
      `${API_BASE}/api/v1/auth/invites/${token}/confirm`,
    ]);
  });

  it("the JSON helper's callers are prefixed too", async () => {
    const calls = captureFetch({ body: { company_id: "x" } });
    const portal = await loadPortal();

    await portal.currentSession();
    await portal.getTransfer("33333333-3333-3333-3333-333333333333");
    await portal.listTransfers({});

    for (const call of calls) {
      expect(call.url.startsWith(`${API_BASE}/api/v1/`)).toBe(true);
    }
  });
});

describe("what the transports must and must not send", () => {
  it("an upload sets no Content-Type, so the browser writes the boundary", async () => {
    const calls = captureFetch({ body: {} });
    const { uploadDocument } = await loadPortal();

    await uploadDocument(
      "11111111-1111-1111-1111-111111111111",
      "salary_slip",
      new File([new Uint8Array([1])], "x.pdf", { type: "application/pdf" }),
    );

    const headers = calls[0].init.headers as Record<string, string>;
    // Setting this by hand overrides the multipart boundary and produces a
    // body the server cannot parse.
    expect(Object.keys(headers).map((k) => k.toLowerCase())).not.toContain(
      "content-type",
    );
  });

  it("both transports send the CSRF header and the session cookie", async () => {
    const calls = captureFetch({ body: {} });
    const { uploadDocument, collectDocument } = await loadPortal();

    await uploadDocument(
      "11111111-1111-1111-1111-111111111111",
      "salary_slip",
      new File([new Uint8Array([1])], "x.pdf", { type: "application/pdf" }),
    );
    await collectDocument("11111111-1111-1111-1111-111111111111", "form_16");

    for (const call of calls) {
      const headers = call.init.headers as Record<string, string>;
      expect(headers["X-Requested-With"]).toBe("DocFlowPortal");
      // Without this the browser omits the session cookie cross-origin and
      // every request is anonymous.
      expect(call.init.credentials).toBe("include");
    }
  });

  it("an upload sends the file under the field name the API reads", async () => {
    const calls = captureFetch({ body: {} });
    const { uploadDocument } = await loadPortal();

    await uploadDocument(
      "11111111-1111-1111-1111-111111111111",
      "salary_slip",
      new File([new Uint8Array([1, 2])], "payslip.pdf", {
        type: "application/pdf",
      }),
    );

    const body = calls[0].init.body as FormData;
    expect(body).toBeInstanceOf(FormData);
    expect(body.get("file")).toBeInstanceOf(File);
  });
});
