// @vitest-environment jsdom

/**
 * The employee-routing page, rendered.
 *
 * What this page gets wrong if nobody checks:
 *
 * ONE: the untagged queue must be what loads first. An unrouted employee's
 * transfers are invisible to every branch-assigned member, so a page that
 * opened on "everyone" would bury the only work that matters on this screen.
 *
 * TWO: a member must not be fetched for. Every route behind it needs
 * locations:manage, reading included, because a list of every former employee
 * and their branch IS the cross-branch view transfer routing withholds. The
 * branches page is the opposite - reading there is open to everyone - and
 * getting either backwards produces a wrong page, as the branches live check
 * showed.
 *
 * THREE: the filter must reset the page number. Changing the filter while on
 * page 3 would otherwise land the reader on an empty page of a list that is
 * not empty.
 *
 * FOUR: these are not accounts. The page must say so, because "employees" and
 * the colleagues on the Team page are easy to confuse and they are managed in
 * opposite directions.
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
// One stable router object; a fresh one per render re-fires the page's effect
// in a loop, as the branches tests found.
const router = { replace, push: vi.fn(), refresh: vi.fn() };
vi.mock("next/navigation", () => ({ useRouter: () => router }));

const { currentSession, listRoutableEmployees, listBranches, setEmployeeBranch } =
  vi.hoisted(() => ({
    currentSession: vi.fn(),
    listRoutableEmployees: vi.fn(),
    listBranches: vi.fn(),
    setEmployeeBranch: vi.fn(),
  }));

vi.mock("@/lib/portal", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/portal")>();
  return {
    ...actual,
    currentSession,
    listRoutableEmployees,
    listBranches,
    setEmployeeBranch,
  };
});

import EmployeesPage from "@/app/dashboard/employees/page";
import { PortalError } from "@/lib/portal";

const MUMBAI = "7ebdefcb-c7cc-47a0-ac84-514ea34fa66a";
const CLOSED = "7ebdefcb-c7cc-47a0-ac84-514ea34fa66b";
const ASHA = "66666666-0000-0000-0000-000000000001";
const SAMEISH = "66666666-0000-0000-0000-000000000002";

function session(role: string) {
  return {
    user: {
      id: "u1",
      email: "priya@acme.example",
      full_name: "Priya Nair",
      role,
      location_id: null,
      location_name: null,
    },
    company_id: "c1",
    company_name: "Acme Pvt Ltd",
    company_status: "verified",
    expires_at: null,
  };
}

// Two people with the SAME NAME, which is why the address is shown.
const UNTAGGED = {
  employees: [
    { id: ASHA, full_name: "Asha Menon", email: "asha.menon@acme.example",
      employee_code: null, employment_end: "2026-08-31",
      location_id: null, location_name: null },
    { id: SAMEISH, full_name: "Asha Menon", email: "a.menon2@acme.example",
      employee_code: null, employment_end: null,
      location_id: null, location_name: null },
  ],
  total: 2,
  limit: 50,
  offset: 0,
};

const EVERYONE = {
  employees: [
    ...UNTAGGED.employees,
    { id: "66666666-0000-0000-0000-000000000003", full_name: "Bhavna Rao",
      email: "bhavna@acme.example", employee_code: "E-204",
      employment_end: null, location_id: MUMBAI, location_name: "Mumbai" },
  ],
  total: 3,
  limit: 50,
  offset: 0,
};

const BRANCHES = {
  total: 2,
  locations: [
    { id: MUMBAI, name: "Mumbai", code: null, archived_at: null,
      created_at: "2026-09-01T00:00:00Z" },
    { id: CLOSED, name: "Surat", code: null,
      archived_at: "2026-10-01T00:00:00Z", created_at: "2026-09-02T00:00:00Z" },
  ],
};

function row(text: string): HTMLElement {
  return screen.getByText(text).closest("li")!;
}

beforeEach(() => {
  replace.mockReset();
  currentSession.mockReset().mockResolvedValue(session("admin"));
  listRoutableEmployees.mockReset().mockResolvedValue(UNTAGGED);
  listBranches.mockReset().mockResolvedValue(BRANCHES);
  setEmployeeBranch.mockReset();
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

// -----------------------------------------------------------------------------
// What loads, and for whom
// -----------------------------------------------------------------------------

describe("what loads first", () => {
  it("opens on the untagged queue", async () => {
    render(<EmployeesPage />);
    await screen.findByText("asha.menon@acme.example");

    // The only work on this screen. Opening on "everyone" would bury it.
    expect(listRoutableEmployees).toHaveBeenCalledWith(
      expect.objectContaining({ untagged: true, offset: 0 }),
    );
    expect(screen.getByText(/waiting to be routed/i)).toBeTruthy();
  });

  it("says what being unrouted costs", async () => {
    render(<EmployeesPage />);
    await screen.findByText(/waiting to be routed/i);

    expect(
      screen.getByText(/visible only to owners and admins/i),
    ).toBeTruthy();
  });

  it("says these are not accounts", async () => {
    render(<EmployeesPage />);
    await screen.findByText(/waiting to be routed/i);

    // Easy to confuse with the colleagues on the Team page, and managed in
    // the opposite direction.
    expect(screen.getByText(/not accounts/i)).toBeTruthy();
  });

  it("does not fetch anything for a member", async () => {
    currentSession.mockResolvedValue(session("member"));

    render(<EmployeesPage />);

    expect(
      await screen.findByText(/only an owner or an admin can see and change/i),
    ).toBeTruthy();
    expect(listRoutableEmployees).not.toHaveBeenCalled();
  });

  it("explains itself to a company still being reviewed", async () => {
    currentSession.mockResolvedValue({
      ...session("admin"),
      company_status: "pending_verification",
    });

    render(<EmployeesPage />);

    expect(await screen.findByText(/still being reviewed/i)).toBeTruthy();
  });

  it("sends an unauthenticated visitor to sign in", async () => {
    currentSession.mockRejectedValue(new PortalError("nope", 401));

    render(<EmployeesPage />);

    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"));
  });
});

// -----------------------------------------------------------------------------
// Telling two people apart
// -----------------------------------------------------------------------------

describe("identifying the right person", () => {
  it("shows each address, because two people share a name here", async () => {
    render(<EmployeesPage />);
    await screen.findByText("asha.menon@acme.example");

    // Tagging the wrong one shows their documents to a branch that should
    // not see them, and the names are identical.
    expect(screen.getByText("asha.menon@acme.example")).toBeTruthy();
    expect(screen.getByText(/a\.menon2@acme\.example/)).toBeTruthy();
    expect(screen.getAllByText("Asha Menon")).toHaveLength(2);
  });

  it("shows the employee code and leaving date when there are any", async () => {
    listRoutableEmployees.mockResolvedValue(EVERYONE);
    render(<EmployeesPage />);
    await screen.findByText("Bhavna Rao");

    expect(within(row("Bhavna Rao")).getByText(/E-204/)).toBeTruthy();
    expect(
      within(row("asha.menon@acme.example")).getByText(/left 2026-08-31/),
    ).toBeTruthy();
  });

  it("marks who is not routed", async () => {
    listRoutableEmployees.mockResolvedValue(EVERYONE);
    render(<EmployeesPage />);
    await screen.findByText("Bhavna Rao");

    // Matched on the explanation, not on "not routed" alone: the branch
    // picker in every row carries a "Not routed" option, so the looser
    // matcher found two elements and said so.
    expect(
      within(row("asha.menon@acme.example")).getByText(
        /only owners and admins see their requests/i,
      ),
    ).toBeTruthy();
    expect(
      within(row("Bhavna Rao")).queryByText(
        /only owners and admins see their requests/i,
      ),
    ).toBeNull();
  });
});

// -----------------------------------------------------------------------------
// Routing
// -----------------------------------------------------------------------------

describe("routing somebody", () => {
  it("sets the branch on the row that was changed", async () => {
    setEmployeeBranch.mockResolvedValue({
      ...UNTAGGED.employees[0],
      location_id: MUMBAI,
      location_name: "Mumbai",
    });
    render(<EmployeesPage />);
    await screen.findByText("asha.menon@acme.example");

    await userEvent.selectOptions(
      within(row("asha.menon@acme.example")).getByLabelText(/branch/i),
      MUMBAI,
    );

    await waitFor(() =>
      expect(setEmployeeBranch).toHaveBeenCalledWith(ASHA, MUMBAI),
    );
    const message = await screen.findByText(/routed to Mumbai/i);
    expect(row("asha.menon@acme.example").contains(message)).toBe(true);
  });

  it("clears a branch with null rather than an empty string", async () => {
    listRoutableEmployees.mockResolvedValue(EVERYONE);
    setEmployeeBranch.mockResolvedValue({
      ...EVERYONE.employees[2],
      location_id: null,
      location_name: null,
    });
    render(<EmployeesPage />);
    await screen.findByText("Bhavna Rao");

    await userEvent.selectOptions(
      within(row("Bhavna Rao")).getByLabelText(/branch/i),
      "",
    );

    await waitFor(() =>
      expect(setEmployeeBranch).toHaveBeenCalledWith(
        "66666666-0000-0000-0000-000000000003",
        null,
      ),
    );
  });

  it("offers only branches that can still be assigned", async () => {
    render(<EmployeesPage />);
    await screen.findByText("asha.menon@acme.example");

    const picker = within(row("asha.menon@acme.example")).getByLabelText(
      /branch/i,
    );
    const options = within(picker)
      .getAllByRole("option")
      .map((option) => option.textContent);
    expect(options).toContain("Mumbai");
    // The API refuses an archived branch, so offering it offers a failure.
    expect(options).not.toContain("Surat");
  });

  it("shows a refusal on that row and nowhere else", async () => {
    setEmployeeBranch.mockRejectedValue(
      new PortalError("That branch is not available for routing.", 409),
    );
    render(<EmployeesPage />);
    await screen.findByText("asha.menon@acme.example");

    await userEvent.selectOptions(
      within(row("asha.menon@acme.example")).getByLabelText(/branch/i),
      MUMBAI,
    );

    const message = await screen.findByText(/not available for routing/i);
    expect(row("asha.menon@acme.example").contains(message)).toBe(true);
    expect(row("a.menon2@acme.example").contains(message)).toBe(false);
  });

  it("says there is nothing to route to when no branch exists", async () => {
    listBranches.mockResolvedValue({ total: 0, locations: [] });
    render(<EmployeesPage />);
    await screen.findByText("asha.menon@acme.example");

    expect(screen.getByText(/nothing to route to/i)).toBeTruthy();
    // No picker to offer, so none is shown.
    expect(screen.queryByLabelText(/branch/i)).toBeNull();
  });
});

// -----------------------------------------------------------------------------
// The filter and the pages
// -----------------------------------------------------------------------------

describe("the filter and paging", () => {
  it("switches to everyone without the untagged flag", async () => {
    render(<EmployeesPage />);
    await screen.findByText("asha.menon@acme.example");
    listRoutableEmployees.mockResolvedValue(EVERYONE);

    await userEvent.click(screen.getByRole("button", { name: /everyone/i }));

    await waitFor(() =>
      expect(listRoutableEmployees).toHaveBeenLastCalledWith(
        expect.objectContaining({ untagged: false }),
      ),
    );
    expect(await screen.findByText("Bhavna Rao")).toBeTruthy();
  });

  it("resets to the first page when the filter changes", async () => {
    // Enough rows that paging appears.
    const many = {
      employees: UNTAGGED.employees,
      total: 120,
      limit: 50,
      offset: 0,
    };
    listRoutableEmployees.mockResolvedValue(many);
    render(<EmployeesPage />);
    await screen.findByText("asha.menon@acme.example");

    await userEvent.click(screen.getByRole("button", { name: /next/i }));
    await waitFor(() =>
      expect(listRoutableEmployees).toHaveBeenLastCalledWith(
        expect.objectContaining({ offset: 50 }),
      ),
    );

    await userEvent.click(screen.getByRole("button", { name: /everyone/i }));

    // Page 2 of the other list would be an empty page of a list that is not
    // empty.
    await waitFor(() =>
      expect(listRoutableEmployees).toHaveBeenLastCalledWith(
        expect.objectContaining({ untagged: false, offset: 0 }),
      ),
    );
  });

  it("hides paging when everything fits on one page", async () => {
    render(<EmployeesPage />);
    await screen.findByText("asha.menon@acme.example");

    expect(screen.queryByRole("button", { name: /next/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /previous/i })).toBeNull();
  });

  it("says where in the list you are", async () => {
    listRoutableEmployees.mockResolvedValue({
      employees: UNTAGGED.employees,
      total: 120,
      limit: 50,
      offset: 0,
    });
    render(<EmployeesPage />);
    await screen.findByText("asha.menon@acme.example");

    expect(screen.getByText(/of 120/)).toBeTruthy();
  });

  it("says plainly when the queue is empty", async () => {
    listRoutableEmployees.mockResolvedValue({
      employees: [], total: 0, limit: 50, offset: 0,
    });
    render(<EmployeesPage />);

    expect(
      await screen.findByText(/everyone has been routed/i),
    ).toBeTruthy();
  });
});
