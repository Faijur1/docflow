/**
 * The team client: URLs, the CSRF header, and exactly what each call sends.
 *
 * Six new endpoints is six new chances to repeat the missing-/api/v1 bug from
 * ceff262, which tsc and the production build both accepted.
 *
 * The bodies matter as much as the URLs here. PATCH is partial, and the API
 * distinguishes "leave the branch alone" from "clear the branch" by whether
 * the field is PRESENT - so a client that always sent location_id would
 * unroute somebody on every role edit, and they would then see an empty queue
 * with no explanation.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const API_BASE = "http://api.test.local";
const USER = "bfa1a94b-412a-4157-8a3c-fd4216ee827c";
const INVITE = "0a138d32-b876-4d78-922d-05be130f9d74";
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

describe("team endpoints are under /api/v1", () => {
  it("listColleagues gets the prefixed path", async () => {
    const calls = captureFetch({ body: { users: [] } });
    const { listColleagues } = await loadPortal();

    await listColleagues();

    expect(calls[0].url).toBe(`${API_BASE}/api/v1/auth/users`);
  });

  it("listInvitations gets the prefixed path", async () => {
    const calls = captureFetch({ body: { invites: [] } });
    const { listInvitations } = await loadPortal();

    await listInvitations();

    expect(calls[0].url).toBe(`${API_BASE}/api/v1/auth/invites`);
  });

  it("inviteColleague posts to the prefixed path", async () => {
    const calls = captureFetch({ body: { message: "ok" } });
    const { inviteColleague } = await loadPortal();

    await inviteColleague({
      email: "x@acme.example",
      full_name: "X",
      role: "member",
    });

    expect(calls[0].url).toBe(`${API_BASE}/api/v1/auth/invites`);
    expect(calls[0].init.method).toBe("POST");
  });

  it("revokeInvitation posts to the prefixed path with the id escaped", async () => {
    const calls = captureFetch({ body: { id: INVITE } });
    const { revokeInvitation } = await loadPortal();

    await revokeInvitation(INVITE);

    expect(calls[0].url).toBe(
      `${API_BASE}/api/v1/auth/invites/${INVITE}/revoke`,
    );
    expect(calls[0].init.method).toBe("POST");
  });

  it("updateColleague patches the prefixed path", async () => {
    const calls = captureFetch({ body: { id: USER } });
    const { updateColleague } = await loadPortal();

    await updateColleague(USER, { role: "admin" });

    expect(calls[0].url).toBe(`${API_BASE}/api/v1/auth/users/${USER}`);
    expect(calls[0].init.method).toBe("PATCH");
  });

  it("setColleagueDisabled puts to the prefixed path", async () => {
    const calls = captureFetch({ body: { id: USER } });
    const { setColleagueDisabled } = await loadPortal();

    await setColleagueDisabled(USER, true);

    expect(calls[0].url).toBe(
      `${API_BASE}/api/v1/auth/users/${USER}/disabled`,
    );
    expect(calls[0].init.method).toBe("PUT");
  });
});

describe("writes carry the CSRF header", () => {
  it.each([
    ["inviteColleague", async (p: Awaited<ReturnType<typeof loadPortal>>) =>
      p.inviteColleague({ email: "a@b.example", full_name: "A", role: "member" })],
    ["revokeInvitation", async (p: Awaited<ReturnType<typeof loadPortal>>) =>
      p.revokeInvitation(INVITE)],
    ["updateColleague", async (p: Awaited<ReturnType<typeof loadPortal>>) =>
      p.updateColleague(USER, { role: "admin" })],
    ["setColleagueDisabled", async (p: Awaited<ReturnType<typeof loadPortal>>) =>
      p.setColleagueDisabled(USER, true)],
  ])("%s sends X-Requested-With", async (_name, act) => {
    const calls = captureFetch({ body: { message: "ok", id: USER } });
    const portal = await loadPortal();

    await act(portal);

    const headers = calls[0].init.headers as Record<string, string>;
    expect(headers["X-Requested-With"]).toBe("DocFlowPortal");
  });
});

describe("what the branch field means", () => {
  it("omits location_id when no branch was chosen on an invite", async () => {
    const calls = captureFetch({ body: { message: "ok" } });
    const { inviteColleague } = await loadPortal();

    await inviteColleague({
      email: "x@acme.example",
      full_name: "X",
      role: "member",
      location_id: null,
    });

    // Absent, so the request says "no branch was given" rather than "set the
    // branch to nothing".
    expect(bodyOf(calls[0].init)).toEqual({
      email: "x@acme.example",
      full_name: "X",
      role: "member",
    });
  });

  it("sends location_id on an invite when a branch was chosen", async () => {
    const calls = captureFetch({ body: { message: "ok" } });
    const { inviteColleague } = await loadPortal();

    await inviteColleague({
      email: "x@acme.example",
      full_name: "X",
      role: "admin",
      location_id: BRANCH,
    });

    expect(bodyOf(calls[0].init)).toEqual({
      email: "x@acme.example",
      full_name: "X",
      role: "admin",
      location_id: BRANCH,
    });
  });

  it("sends ONLY the role when only the role changes", async () => {
    const calls = captureFetch({ body: { id: USER } });
    const { updateColleague } = await loadPortal();

    await updateColleague(USER, { role: "admin" });

    // The whole point: a body carrying location_id would be read as "set the
    // branch", and an undefined-shaped value would clear it.
    expect(bodyOf(calls[0].init)).toEqual({ role: "admin" });
  });

  it("sends an explicit null to clear a branch", async () => {
    const calls = captureFetch({ body: { id: USER } });
    const { updateColleague } = await loadPortal();

    await updateColleague(USER, { location_id: null });

    expect(bodyOf(calls[0].init)).toEqual({ location_id: null });
  });

  it("omits the reason when disabling without one", async () => {
    const calls = captureFetch({ body: { id: USER } });
    const { setColleagueDisabled } = await loadPortal();

    await setColleagueDisabled(USER, true);

    expect(bodyOf(calls[0].init)).toEqual({ disabled: true });
  });

  it("always sends disabled, including false", async () => {
    const calls = captureFetch({ body: { id: USER } });
    const { setColleagueDisabled } = await loadPortal();

    await setColleagueDisabled(USER, false);

    // Omitting it would let the API pick a side, and the two sides are
    // "keeps working" and "stops now".
    expect(bodyOf(calls[0].init)).toEqual({ disabled: false });
  });
});

describe("failures surface as PortalError", () => {
  it("passes through the refusal for an accepted invitation", async () => {
    captureFetch({
      status: 409,
      body: {
        error: {
          message:
            "That invitation has already been accepted, so it cannot be withdrawn.",
        },
      },
    });
    const { revokeInvitation } = await loadPortal();

    await expect(revokeInvitation(INVITE)).rejects.toThrowError(
      /already been accepted/,
    );
  });

  it("marks a 401 as unauthenticated so the page can redirect", async () => {
    captureFetch({
      status: 401,
      body: { error: { message: "Invalid or missing credentials." } },
    });
    const { listColleagues, PortalError } = await loadPortal();

    await expect(listColleagues()).rejects.toSatisfy(
      (caught: unknown) =>
        caught instanceof PortalError && caught.isUnauthenticated,
    );
  });
});
