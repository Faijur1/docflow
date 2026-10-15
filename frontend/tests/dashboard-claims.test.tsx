// @vitest-environment jsdom

/**
 * The claim queue on the transfer list.
 *
 * Three things only a rendered test catches here.
 *
 * ONE: the Claim button must not navigate. The row is a link to the transfer,
 * and a button nested inside an anchor follows it when clicked - so claiming
 * from the queue would also leave the queue you were triaging. The control is
 * a sibling of the link for that reason, and this pins it.
 *
 * TWO: the filter must reset the page number. Narrowing to "Unclaimed" while
 * on page 3 would otherwise land on an empty page of a list that is not
 * empty - the same trap the status tabs already avoid.
 *
 * THREE: Claim is offered only when nobody holds it, and only to a person.
 * An API key has nobody behind it, so the API refuses a claim it could not
 * name; offering the button would be offering a failure.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";

const replace = vi.fn();
const push = vi.fn();
const router = { replace, push, refresh: vi.fn() };
vi.mock("next/navigation", () => ({ useRouter: () => router }));

const { currentSession, listTransfers, claimTransfer } = vi.hoisted(() => ({
  currentSession: vi.fn(),
  listTransfers: vi.fn(),
  claimTransfer: vi.fn(),
}));

vi.mock("@/lib/portal", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/portal")>();
  return { ...actual, currentSession, listTransfers, claimTransfer };
});

import DashboardPage from "@/app/dashboard/page";
import { PortalError } from "@/lib/portal";

const COMPANY = "11111111-1111-1111-1111-111111111111";
const OTHER = "22222222-2222-2222-2222-222222222222";
const ME = "aaaaaaaa-0000-0000-0000-000000000001";
const COLLEAGUE = "aaaaaaaa-0000-0000-0000-000000000002";

const UNCLAIMED = "33333333-0000-0000-0000-000000000001";
const MINE = "33333333-0000-0000-0000-000000000002";
const THEIRS = "33333333-0000-0000-0000-000000000003";

function session(userId: string | null) {
  return {
    user: userId
      ? {
          id: userId,
          email: "priya@acme.example",
          full_name: "Priya Nair",
          role: "member",
          location_id: null,
          location_name: null,
        }
      : null,
    company_id: COMPANY,
    company_name: "Old Employer Pvt Ltd",
    company_status: "verified",
    expires_at: null,
  };
}

function transfer(id: string, assignment: unknown, name: string) {
  return {
    id,
    from_company_id: COMPANY,
    to_company_id: OTHER,
    from_company_name: "Old Employer Pvt Ltd",
    to_company_name: "New Employer Pvt Ltd",
    employee: {
      id: "e1",
      full_name: name,
      employee_code: null,
      employment_start: null,
      employment_end: null,
    },
    requested_documents: ["experience_letter"],
    status: "in_progress",
    has_active_consent: false,
    consented_scope: [],
    requested_at: "2026-10-01T00:00:00Z",
    consent_requested_at: null,
    consented_at: null,
    started_at: null,
    completed_at: null,
    failure_code: null,
    failure_detail: null,
    delivery_endpoint: null,
    consent_expires_at: null,
    fulfilment: null,
    documents: [],
    assignment,
  };
}

const ROWS = {
  transfers: [
    transfer(UNCLAIMED, null, "Asha Menon"),
    transfer(
      MINE,
      {
        id: "a2", transfer_id: MINE, claimed_by: ME,
        claimed_by_name: "Priya Nair",
        claimed_at: "2026-10-10T00:00:00Z", released_at: null,
      },
      "Bhavna Rao",
    ),
    transfer(
      THEIRS,
      {
        id: "a3", transfer_id: THEIRS, claimed_by: COLLEAGUE,
        claimed_by_name: "Ravi Kumar",
        claimed_at: "2026-10-10T00:00:00Z", released_at: null,
      },
      "Charu Pillai",
    ),
  ],
  total: 3,
  limit: 25,
  offset: 0,
};

function row(name: string): HTMLElement {
  // The claim bar is a sibling of the link, both inside the row's card.
  return screen.getByText(name).closest("div.rounded-lg")!;
}

beforeEach(() => {
  replace.mockReset();
  push.mockReset();
  currentSession.mockReset().mockResolvedValue(session(ME));
  listTransfers.mockReset().mockResolvedValue(ROWS);
  claimTransfer.mockReset();
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

// -----------------------------------------------------------------------------
// Who holds what
// -----------------------------------------------------------------------------

describe("who is handling each row", () => {
  it("says so for unclaimed, mine and a colleague's", async () => {
    render(<DashboardPage />);
    await screen.findByText("Asha Menon");

    expect(
      within(row("Asha Menon")).getByText(/nobody here has picked this up/i),
    ).toBeTruthy();
    expect(
      within(row("Bhavna Rao")).getByText(/you are handling this/i),
    ).toBeTruthy();
    expect(
      within(row("Charu Pillai")).getByText(/ravi kumar is handling this/i),
    ).toBeTruthy();
  });

  it("offers Claim only on the unclaimed row", async () => {
    render(<DashboardPage />);
    await screen.findByText("Asha Menon");

    expect(
      within(row("Asha Menon")).getByRole("button", { name: /^claim$/i }),
    ).toBeTruthy();
    expect(
      within(row("Bhavna Rao")).queryByRole("button", { name: /^claim$/i }),
    ).toBeNull();
    expect(
      within(row("Charu Pillai")).queryByRole("button", { name: /^claim$/i }),
    ).toBeNull();
  });

  it("offers Claim to nobody when there is no person signed in", async () => {
    // What an API-key context looks like: no user block at all. The API
    // refuses a claim it cannot name, so the button would be a failure.
    currentSession.mockResolvedValue(session(null));
    render(<DashboardPage />);
    await screen.findByText("Asha Menon");

    expect(screen.queryByRole("button", { name: /^claim$/i })).toBeNull();
  });
});

// -----------------------------------------------------------------------------
// Claiming from the queue
// -----------------------------------------------------------------------------

describe("claiming from the list", () => {
  it("claims the right transfer and reloads", async () => {
    claimTransfer.mockResolvedValue({ id: "a1" });
    render(<DashboardPage />);
    await screen.findByText("Asha Menon");
    const before = listTransfers.mock.calls.length;

    await userEvent.click(
      within(row("Asha Menon")).getByRole("button", { name: /^claim$/i }),
    );

    await waitFor(() => expect(claimTransfer).toHaveBeenCalledWith(UNCLAIMED));
    // Reloaded, so the row shows its new state rather than a stale one.
    await waitFor(() =>
      expect(listTransfers.mock.calls.length).toBeGreaterThan(before),
    );
  });

  it("keeps the Claim button outside the row's link", async () => {
    render(<DashboardPage />);
    await screen.findByText("Asha Menon");

    const button = within(row("Asha Menon")).getByRole("button", {
      name: /^claim$/i,
    });

    // STRUCTURAL, deliberately. The first version of this clicked Claim and
    // asserted the router was not called - which could never fail: next/link
    // is not mocked here and jsdom does not implement navigation, so nothing
    // records the navigation either way. A sabotage that moved the button
    // inside the anchor passed it.
    //
    // A button inside an anchor follows that anchor when clicked, so the
    // constraint is where it sits, and that is what this asserts.
    expect(button.closest("a")).toBeNull();
    // The link itself is present, so this is not passing by the row having
    // no link at all.
    expect(row("Asha Menon").querySelector("a")).not.toBeNull();
  });

  it("shows a lost race on that row and nowhere else", async () => {
    claimTransfer.mockRejectedValue(
      new PortalError("Ravi Kumar is already handling this request.", 409),
    );
    render(<DashboardPage />);
    await screen.findByText("Asha Menon");

    await userEvent.click(
      within(row("Asha Menon")).getByRole("button", { name: /^claim$/i }),
    );

    const message = await screen.findByText(/already handling this request/i);
    expect(row("Asha Menon").contains(message)).toBe(true);
    expect(row("Bhavna Rao").contains(message)).toBe(false);
  });
});

// -----------------------------------------------------------------------------
// The queue filter
// -----------------------------------------------------------------------------

describe("the queue filter", () => {
  it("starts unfiltered", async () => {
    render(<DashboardPage />);
    await screen.findByText("Asha Menon");

    expect(listTransfers).toHaveBeenCalledWith(
      expect.objectContaining({ assigned: undefined }),
    );
  });

  it("asks for unclaimed and mine", async () => {
    render(<DashboardPage />);
    await screen.findByText("Asha Menon");

    await userEvent.click(screen.getByRole("button", { name: /unclaimed/i }));
    await waitFor(() =>
      expect(listTransfers).toHaveBeenLastCalledWith(
        expect.objectContaining({ assigned: "unclaimed" }),
      ),
    );

    await userEvent.click(screen.getByRole("button", { name: /^mine$/i }));
    await waitFor(() =>
      expect(listTransfers).toHaveBeenLastCalledWith(
        expect.objectContaining({ assigned: "mine" }),
      ),
    );
  });

  it("goes back to no filter rather than a third value", async () => {
    render(<DashboardPage />);
    await screen.findByText("Asha Menon");

    await userEvent.click(screen.getByRole("button", { name: /unclaimed/i }));
    await waitFor(() =>
      expect(listTransfers).toHaveBeenLastCalledWith(
        expect.objectContaining({ assigned: "unclaimed" }),
      ),
    );

    await userEvent.click(screen.getByRole("button", { name: /everyone's/i }));

    await waitFor(() =>
      expect(listTransfers).toHaveBeenLastCalledWith(
        expect.objectContaining({ assigned: undefined }),
      ),
    );
  });

  it("resets to the first page when the queue filter changes", async () => {
    listTransfers.mockResolvedValue({ ...ROWS, total: 80 });
    render(<DashboardPage />);
    await screen.findByText("Asha Menon");

    await userEvent.click(screen.getByRole("button", { name: /next/i }));
    await waitFor(() =>
      expect(listTransfers).toHaveBeenLastCalledWith(
        expect.objectContaining({ offset: 25 }),
      ),
    );

    await userEvent.click(screen.getByRole("button", { name: /unclaimed/i }));

    await waitFor(() =>
      expect(listTransfers).toHaveBeenLastCalledWith(
        expect.objectContaining({ assigned: "unclaimed", offset: 0 }),
      ),
    );
  });

  it("keeps the status filter when the queue filter changes", async () => {
    render(<DashboardPage />);
    await screen.findByText("Asha Menon");

    await userEvent.click(screen.getByRole("button", { name: /in progress/i }));
    await waitFor(() =>
      expect(listTransfers).toHaveBeenLastCalledWith(
        expect.objectContaining({ status: "in_progress" }),
      ),
    );

    await userEvent.click(screen.getByRole("button", { name: /^mine$/i }));

    // Two independent filters; narrowing one must not widen the other.
    await waitFor(() =>
      expect(listTransfers).toHaveBeenLastCalledWith(
        expect.objectContaining({ status: "in_progress", assigned: "mine" }),
      ),
    );
  });
});
