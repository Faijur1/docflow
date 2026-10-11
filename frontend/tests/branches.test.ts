/**
 * The branch client: URLs, the CSRF header, and what each call actually sends.
 *
 * The URL assertions are here for the same reason tests/portal-urls.test.ts
 * exists: NEXT_PUBLIC_API_URL carries no path, every call writes /api/v1 into
 * its own path string, and a wrong URL is a string that tsc and the production
 * build both accept. Four new endpoints is four new chances to repeat the bug
 * that shipped in ceff262.
 *
 * The body assertions matter more than they look. PATCH is partial: sending a
 * field nobody edited would rewrite it, and `code: ""` is not the same request
 * as leaving the code alone. Archiving is the same call with one field, so a
 * bug that padded the body would silently rename a branch while archiving it.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const API_BASE = "http://api.test.local";
const BRANCH = "7ebdefcb-c7cc-47a0-ac84-514ea34fa66a";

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

async function loadPortal() {
  vi.stubEnv("NEXT_PUBLIC_API_URL", API_BASE);
  vi.resetModules();
  return import("@/lib/portal");
}

function bodyOf(init: RequestInit): Record<string, unknown> {
  return JSON.parse(String(init.body));
}

beforeEach(() => {
  vi.resetModules();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("branch endpoints are under /api/v1", () => {
  it("listBranches gets the prefixed path", async () => {
    const calls = captureFetch({ body: { locations: [], total: 0 } });
    const { listBranches } = await loadPortal();

    await listBranches();

    expect(calls[0].url).toBe(`${API_BASE}/api/v1/companies/locations`);
    expect(calls[0].init.method ?? "GET").toBe("GET");
  });

  it("createBranch posts to the prefixed path", async () => {
    const calls = captureFetch({ body: { id: BRANCH, name: "Mumbai" } });
    const { createBranch } = await loadPortal();

    await createBranch({ name: "Mumbai" });

    expect(calls[0].url).toBe(`${API_BASE}/api/v1/companies/locations`);
    expect(calls[0].init.method).toBe("POST");
  });

  it("updateBranch patches the prefixed path with the id escaped", async () => {
    const calls = captureFetch({ body: { id: BRANCH, name: "Mumbai" } });
    const { updateBranch } = await loadPortal();

    await updateBranch(BRANCH, { archived: true });

    expect(calls[0].url).toBe(
      `${API_BASE}/api/v1/companies/locations/${BRANCH}`,
    );
    expect(calls[0].init.method).toBe("PATCH");
  });
});

describe("writes carry the CSRF header", () => {
  it.each([
    ["createBranch", async (p: Awaited<ReturnType<typeof loadPortal>>) =>
      p.createBranch({ name: "Pune" })],
    ["updateBranch", async (p: Awaited<ReturnType<typeof loadPortal>>) =>
      p.updateBranch(BRANCH, { archived: true })],
  ])("%s sends X-Requested-With", async (_name, act) => {
    const calls = captureFetch({ body: { id: BRANCH, name: "Pune" } });
    const portal = await loadPortal();

    await act(portal);

    const headers = calls[0].init.headers as Record<string, string>;
    // The backend refuses a cookie-authenticated write without this.
    expect(headers["X-Requested-With"]).toBe("DocFlowPortal");
  });
});

describe("what each call sends", () => {
  it("omits the code entirely when it is blank", async () => {
    const calls = captureFetch({ body: { id: BRANCH, name: "Mumbai" } });
    const { createBranch } = await loadPortal();

    await createBranch({ name: "Mumbai", code: "" });

    // Not `code: ""`. The field is absent, so the request says "no code was
    // given" rather than "the code is the empty string".
    expect(bodyOf(calls[0].init)).toEqual({ name: "Mumbai" });
  });

  it("sends the code when there is one", async () => {
    const calls = captureFetch({ body: { id: BRANCH, name: "Bengaluru" } });
    const { createBranch } = await loadPortal();

    await createBranch({ name: "Bengaluru", code: "BLR" });

    expect(bodyOf(calls[0].init)).toEqual({ name: "Bengaluru", code: "BLR" });
  });

  it("archives without touching the name", async () => {
    const calls = captureFetch({ body: { id: BRANCH, name: "Mumbai" } });
    const { updateBranch } = await loadPortal();

    await updateBranch(BRANCH, { archived: true });

    // Exactly one field. A body that also carried the name would rewrite it
    // on every archive, and a stale value in that field would rename the
    // branch as a side effect of retiring it.
    expect(bodyOf(calls[0].init)).toEqual({ archived: true });
  });

  it("restores with archived false rather than omitting it", async () => {
    const calls = captureFetch({ body: { id: BRANCH, name: "Mumbai" } });
    const { updateBranch } = await loadPortal();

    await updateBranch(BRANCH, { archived: false });

    // Omitting it would mean "leave as it is", which is not a restore.
    expect(bodyOf(calls[0].init)).toEqual({ archived: false });
  });

  it("clears a code with an explicit null", async () => {
    const calls = captureFetch({ body: { id: BRANCH, name: "Mumbai" } });
    const { updateBranch } = await loadPortal();

    await updateBranch(BRANCH, { code: null });

    expect(bodyOf(calls[0].init)).toEqual({ code: null });
  });
});

describe("failures surface as PortalError", () => {
  it("maps a duplicate name to its server message", async () => {
    captureFetch({
      status: 409,
      body: {
        error: { message: "A branch with that name or code already exists." },
      },
    });
    const { createBranch, PortalError } = await loadPortal();

    // The server decides this, not the component: two admins typing at the
    // same moment would both pass any check made here.
    await expect(createBranch({ name: "Mumbai" })).rejects.toThrowError(
      /already exists/,
    );
    await expect(createBranch({ name: "Mumbai" })).rejects.toBeInstanceOf(
      PortalError,
    );
  });

  it("marks a 401 as unauthenticated so the page can redirect", async () => {
    captureFetch({
      status: 401,
      body: { error: { message: "Invalid or missing credentials." } },
    });
    const { listBranches, PortalError } = await loadPortal();

    await expect(listBranches()).rejects.toSatisfy(
      (caught: unknown) =>
        caught instanceof PortalError && caught.isUnauthenticated,
    );
  });
});
