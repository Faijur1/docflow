/**
 * The employee-routing client.
 *
 * PUT is the method here, which is the one the CORS allowlist was missing -
 * a preflight the browser refused while every server-side test passed. These
 * cannot catch that (nothing in jsdom or Node enforces CORS); the backend's
 * preflight conformance test does. What these catch is the URL, the query
 * string that decides which list you get, and the required-but-nullable body.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const API_BASE = "http://api.test.local";
const EMPLOYEE = "f9f8f196-9fc3-45da-a6b9-8518db8598bf";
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

const EMPTY = { employees: [], total: 0, limit: 50, offset: 0 };

beforeEach(() => {
  vi.resetModules();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("the list URL", () => {
  it("is under /api/v1", async () => {
    const calls = captureFetch({ body: EMPTY });
    const { listRoutableEmployees } = await loadPortal();

    await listRoutableEmployees();

    expect(calls[0].url).toContain(`${API_BASE}/api/v1/employees?`);
  });

  it("asks for the untagged queue only when requested", async () => {
    const calls = captureFetch({ body: EMPTY });
    const { listRoutableEmployees } = await loadPortal();

    await listRoutableEmployees({ untagged: true });
    await listRoutableEmployees({ untagged: false });

    // Present means "only the unrouted"; absent means everyone. Sending
    // untagged=false would be a different request from omitting it, and the
    // two lists are the whole point of the filter.
    expect(calls[0].url).toContain("untagged=true");
    expect(calls[1].url).not.toContain("untagged");
  });

  it("carries the page window", async () => {
    const calls = captureFetch({ body: EMPTY });
    const { listRoutableEmployees } = await loadPortal();

    await listRoutableEmployees({ limit: 50, offset: 100 });

    expect(calls[0].url).toContain("limit=50");
    expect(calls[0].url).toContain("offset=100");
  });

  it("defaults the window rather than leaving it to the server", async () => {
    const calls = captureFetch({ body: EMPTY });
    const { listRoutableEmployees } = await loadPortal();

    await listRoutableEmployees();

    expect(calls[0].url).toContain("limit=50");
    expect(calls[0].url).toContain("offset=0");
  });
});

describe("setting a branch", () => {
  it("puts to the prefixed path with the id escaped", async () => {
    const calls = captureFetch({ body: { id: EMPLOYEE } });
    const { setEmployeeBranch } = await loadPortal();

    await setEmployeeBranch(EMPLOYEE, BRANCH);

    expect(calls[0].url).toBe(
      `${API_BASE}/api/v1/employees/${EMPLOYEE}/location`,
    );
    expect(calls[0].init.method).toBe("PUT");
  });

  it("sends the CSRF header", async () => {
    const calls = captureFetch({ body: { id: EMPLOYEE } });
    const { setEmployeeBranch } = await loadPortal();

    await setEmployeeBranch(EMPLOYEE, BRANCH);

    const headers = calls[0].init.headers as Record<string, string>;
    expect(headers["X-Requested-With"]).toBe("DocFlowPortal");
  });

  it("always sends location_id, including null to clear it", async () => {
    const calls = captureFetch({ body: { id: EMPLOYEE } });
    const { setEmployeeBranch } = await loadPortal();

    await setEmployeeBranch(EMPLOYEE, BRANCH);
    await setEmployeeBranch(EMPLOYEE, null);

    // Required-but-nullable: the API distinguishes "clear it" from "leave it
    // alone", and an omitted field would silently unroute somebody.
    expect(bodyOf(calls[0].init)).toEqual({ location_id: BRANCH });
    expect(bodyOf(calls[1].init)).toEqual({ location_id: null });
  });
});

describe("failures surface as PortalError", () => {
  it("passes through the refusal for a branch that is not ours", async () => {
    captureFetch({
      status: 409,
      body: { error: { message: "That branch is not available for routing." } },
    });
    const { setEmployeeBranch } = await loadPortal();

    await expect(setEmployeeBranch(EMPLOYEE, BRANCH)).rejects.toThrowError(
      /not available for routing/,
    );
  });

  it("marks a 401 as unauthenticated so the page can redirect", async () => {
    captureFetch({
      status: 401,
      body: { error: { message: "Invalid or missing credentials." } },
    });
    const { listRoutableEmployees, PortalError } = await loadPortal();

    await expect(listRoutableEmployees()).rejects.toSatisfy(
      (caught: unknown) =>
        caught instanceof PortalError && caught.isUnauthenticated,
    );
  });
});
