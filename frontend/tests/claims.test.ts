/**
 * The claim-queue client.
 *
 * The bodies carry the weight. `reason` is optional and must be ABSENT rather
 * than null or empty when nobody gave one, because the API stores what it is
 * sent and an empty reason recorded against a change reads as a reason that
 * was given and said nothing. `assigned` is the same shape of distinction:
 * three meanings, one of which is the absence of the parameter.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const API_BASE = "http://api.test.local";
const TRANSFER = "33333333-3333-3333-3333-333333333333";
const COLLEAGUE = "aaaaaaaa-0000-0000-0000-000000000002";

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

describe("the three claim actions are under /api/v1", () => {
  it.each([
    ["claim", "/claim"],
    ["release", "/release"],
    ["reassign", "/reassign"],
  ])("%s posts to the prefixed path", async (name, suffix) => {
    const calls = captureFetch({ body: { id: "a1" } });
    const portal = await loadPortal();

    if (name === "claim") await portal.claimTransfer(TRANSFER);
    if (name === "release") await portal.releaseTransfer(TRANSFER);
    if (name === "reassign") await portal.reassignTransfer(TRANSFER, COLLEAGUE);

    expect(calls[0].url).toBe(
      `${API_BASE}/api/v1/transfers/${TRANSFER}${suffix}`,
    );
    expect(calls[0].init.method).toBe("POST");
    const headers = calls[0].init.headers as Record<string, string>;
    expect(headers["X-Requested-With"]).toBe("DocFlowPortal");
  });
});

describe("what each action sends", () => {
  it("claims with an empty body", async () => {
    const calls = captureFetch({ body: { id: "a1" } });
    const { claimTransfer } = await loadPortal();

    await claimTransfer(TRANSFER);

    // Who is claiming comes from the session, never from the request - the
    // API reads it from the credential and refuses a key outright.
    expect(bodyOf(calls[0].init)).toEqual({});
  });

  it("omits the reason when none was given", async () => {
    const calls = captureFetch({ body: { id: "a1" } });
    const { releaseTransfer } = await loadPortal();

    await releaseTransfer(TRANSFER);

    expect(bodyOf(calls[0].init)).toEqual({});
  });

  it("omits an empty reason rather than sending one", async () => {
    const calls = captureFetch({ body: { id: "a1" } });
    const { releaseTransfer } = await loadPortal();

    await releaseTransfer(TRANSFER, "");

    // An empty reason stored against a change reads as a reason that was
    // given and said nothing.
    expect(bodyOf(calls[0].init)).toEqual({});
  });

  it("sends the reason when there is one", async () => {
    const calls = captureFetch({ body: { id: "a1" } });
    const { releaseTransfer } = await loadPortal();

    await releaseTransfer(TRANSFER, "On leave until the 20th");

    expect(bodyOf(calls[0].init)).toEqual({
      reason: "On leave until the 20th",
    });
  });

  it("always sends the target when reassigning", async () => {
    const calls = captureFetch({ body: { id: "a1" } });
    const { reassignTransfer } = await loadPortal();

    await reassignTransfer(TRANSFER, COLLEAGUE);
    await reassignTransfer(TRANSFER, COLLEAGUE, "Covering Mumbai this week");

    expect(bodyOf(calls[0].init)).toEqual({ to_user_id: COLLEAGUE });
    expect(bodyOf(calls[1].init)).toEqual({
      to_user_id: COLLEAGUE,
      reason: "Covering Mumbai this week",
    });
  });
});

describe("the queue filter on the list", () => {
  it("sends assigned only when filtering", async () => {
    const calls = captureFetch({
      body: { transfers: [], total: 0, limit: 25, offset: 0 },
    });
    const { listTransfers } = await loadPortal();

    await listTransfers({ assigned: "unclaimed" });
    await listTransfers({ assigned: "mine" });
    await listTransfers();

    expect(calls[0].url).toContain("assigned=unclaimed");
    expect(calls[1].url).toContain("assigned=mine");
    // Absent means no filter. A value for "everyone" would be a third
    // meaning the API does not have.
    expect(calls[2].url).not.toContain("assigned");
  });

  it("combines with the status filter rather than replacing it", async () => {
    const calls = captureFetch({
      body: { transfers: [], total: 0, limit: 25, offset: 0 },
    });
    const { listTransfers } = await loadPortal();

    await listTransfers({ status: "in_progress", assigned: "mine" });

    expect(calls[0].url).toContain("status=in_progress");
    expect(calls[0].url).toContain("assigned=mine");
  });
});

describe("failures surface as PortalError", () => {
  it("passes through the name of whoever won the race", async () => {
    captureFetch({
      status: 409,
      body: { error: { message: "Priya Nair is already handling this request." } },
    });
    const { claimTransfer } = await loadPortal();

    // Two people claiming at once is the normal case; the loser needs
    // somebody to ask.
    await expect(claimTransfer(TRANSFER)).rejects.toThrowError(/Priya Nair/);
  });

  it("passes through the refusal when a key tries to claim", async () => {
    captureFetch({
      status: 409,
      body: {
        error: {
          message:
            "A claim records which person is handling the request, so it must be made by a signed-in user rather than an API key.",
        },
      },
    });
    const { claimTransfer } = await loadPortal();

    await expect(claimTransfer(TRANSFER)).rejects.toThrowError(
      /signed-in user/,
    );
  });
});
